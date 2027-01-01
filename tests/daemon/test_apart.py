"""Inputs that aren't Mycodo's own: each in a process of its own, whatever its code does there.

The service is the one in tests/isolation/hosting.py, which needs no other users. What only users of their
own can show is in tests/isolation/test_service.py.
"""

import asyncio
import contextlib
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mycodo import boards
from mycodo.daemon import apart, questions
from mycodo.daemon.daemon import Daemon
from mycodo.daemon.runner import ERROR, RUNNING, STOPPED
from mycodo.hardware.gpio import Pins
from mycodo.isolation.service import Modules, ServiceError
from mycodo.isolation.wire import ModuleFault
from mycodo.module import ModuleError
from mycodo.services import DeviceService

from ..hardware.test_gpio import PlayedChips, PlayedLine
from ..hardware.test_i2c import make_system
from ..helpers import eventually

# The first user ID of the service that's tried, when it isn't the usual one: a second one beside an installed Mycodo
FIRST_ID = int(os.environ.get("MYCODO_TEST_MODULES_FIRST_ID", 70000))

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(sys.platform == "win32", reason="A process copies itself on Linux only"),
]

# Does what its options and its command say, in its own process
TRIED = """
import asyncio, ctypes, os, signal, socket, subprocess, sys, threading, time
from datetime import UTC, datetime, timedelta
from mycodo.module import Input, ModuleError

MODULE = {
    "kind": "input", "id": "tried", "name": "Tried", "period": 3600,
    "measurements": [
        {"channel": 0, "kind": "temperature", "unit": "fahrenheit", "range": [-40, 300]},
        {"channel": 1, "kind": "humidity", "unit": "percent"},
    ],
    "options": [
        {"id": "setup", "type": "text", "label": "Setup"},
        {"id": "measure", "type": "text", "label": "Measure", "default": "said = {0: 212.0, 1: 55.0}"},
        {"id": "teardown", "type": "text", "label": "Teardown"},
        {"id": "i2c", "type": "i2c", "label": "I2C"},
        {"id": "uart", "type": "uart", "label": "Serial port"},
        {"id": "pin", "type": "gpio_pin", "label": "Pin"},
    ],
    "commands": [{"id": "do", "label": "Do", "fields": [{"id": "code", "type": "text", "label": "Code"}]}],
}

class Tried(Input):
    def _do(self, code):
        found = {"self": self}
        exec(code or "", globals(), found)
        return found.get("said")
    def setup(self): self._do(self.options.setup)
    def measure(self): return self._do(self.options.measure)
    def teardown(self): self._do(self.options.teardown)
    def do(self, code): return self._do(code)
"""

# The same with async def methods
ASYNC = """
import asyncio, os, time
from mycodo.module import Input

MODULE = {
    "kind": "input", "id": "async_tried", "name": "Async", "period": 3600,
    "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}],
    "options": [{"id": "way", "type": "text", "label": "Way"}],
    "commands": [{"id": "pid", "label": "Pid"}],
}

class Async(Input):
    async def measure(self):
        if self.options.way == "waits":
            await asyncio.sleep(60)
        while self.options.way == "goes on":
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                pass
        if self.options.way == "asks":
            return self.bus.i2c() and self.history("x", None)
        self.store({0: 1.5})
        return {0: 21.5}
    async def pid(self): return os.getpid()
"""

LISTENS = """
from mycodo.module import Input

MODULE = {
    "kind": "input", "id": "listens", "name": "Listens", "listens": True,
    "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}],
}

class Listens(Input):
    def listen(self):
        while not self.stopping:
            self.store({0: 20.0})
            self.sleep(0.02)
        self.log.info("Stopped as it was asked")
    def teardown(self): self.log.info("Torn down")
"""


class Service:
    """What systemd does for the service: start it at each connection."""

    def __init__(self, folder):
        self.path, self.state = folder / "modules.sock", folder / "state"
        self.state.mkdir()
        # The program that installs libraries, for a test that has one
        self.uv = None
        self.processes = []
        self._listening = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self._listening.bind(str(self.path))
        self._listening.listen()
        self._thread = threading.Thread(target=self._serve)
        self._thread.start()

    def _serve(self):
        while True:
            connection, _ = self._listening.accept()
            with connection:
                connection.settimeout(0.05)
                with contextlib.suppress(TimeoutError):
                    if connection.recv(1, socket.MSG_PEEK) == b"x":
                        return
                connection.setblocking(True)
                words = [sys.executable, "-m", "tests.isolation.hosting", str(connection.fileno()), str(self.state)]
                environment = {**os.environ, "MYCODO_TEST_UV": str(self.uv or "")}
                self.processes.append(subprocess.Popen(words, pass_fds=[connection.fileno()], env=environment))

    def close(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as last:
            last.connect(str(self.path))
            last.send(b"x")
            self._thread.join(10)
        self._listening.close()
        for process in self.processes:
            try:
                process.wait(10)
            finally:
                process.kill()


@pytest.fixture
def service():
    # A socket's path is short: pytest's folders can be too long for one
    folder = Path(tempfile.mkdtemp(prefix="mycodo-"))
    service = Service(folder)
    yield service
    service.close()
    # An environment for libraries is closed to writing once it's built
    for inside, folders, _ in os.walk(folder):
        os.chmod(inside, 0o700)
        # Before it's gone into: what was being installed when Mycodo stopped can have one nobody can open
        for name in folders:
            if not os.path.islink(os.path.join(inside, name)):
                os.chmod(os.path.join(inside, name), 0o700)
    shutil.rmtree(folder)


@pytest.fixture
def chips():
    return PlayedChips()


@pytest.fixture
def system(tmp_path):
    return make_system(tmp_path)


@pytest.fixture
async def daemon(database, registry, store, tmp_path, service, write_module, chips, system):
    for name, text in (("tried", TRIED), ("async_tried", ASYNC), ("listens", LISTENS)):
        registry.add_file(write_module(text, f"{name}.py"))
    assert registry.problems == {}
    pins = Pins(boards.boards()["raspberry_pi_cm4"], chips, sys=tmp_path / "sys", root=tmp_path)
    daemon = Daemon(
        database, registry, store, write_interval=0.02, stop_timeout=1, pins=pins, modules_socket=service.path
    )
    daemon.buses, daemon.devices = system, DeviceService(database, registry, sys=system.sys)
    await daemon.start()
    yield daemon
    if not daemon._stopped:
        await daemon.stop()


@pytest.fixture
def add(daemon, devices):
    async def add(module="tried", period=None, **options):
        device = daemon.devices.add("input", module, options=options)
        if period is not None:
            daemon.devices.update(device.id, period=period)
        elif module != "listens":
            # Only what the test asks for: its own first measurement would come within 5 seconds
            daemon.devices.update(device.id, start_offset=3000)
        daemon.devices.update(device.id, enabled=True)
        await daemon.reload(device.id)
        return device

    return add


async def do(daemon, device, code):
    return await daemon.command(device.id, "do", {"code": code})


def is_there(pid):
    try:
        with open(f"/proc/{pid}/stat") as file:
            return file.read().rsplit(") ", 1)[1][0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        # The second when it ends between being opened and read
        return False


async def test_its_module_runs_in_a_process_of_its_own(daemon, add, store, caplog):
    caplog.set_level(logging.INFO)
    device = await add(
        setup="self.state['setups'] = self.state.get('setups', 0) + 1; print('Set up')",
        teardown="self.log.info('Torn down after %s', self.state['setups'])",
    )
    assert await daemon.measure(device.id) == {0: 212.0, 1: 55.0}
    assert daemon.status_of(device.id).state == RUNNING
    pid = int(await do(daemon, device, "said = os.getpid()"))
    assert pid != os.getpid() and is_there(pid)
    # Stored as an Input's of the daemon are: converted, and known to others at once
    first = device.measurements[0].id
    assert daemon.latest([first])[first].value == 100.0
    assert await do(daemon, device, f"said = (self.latest('{first}'), self.latest('none'))") == "(100.0, None)"
    assert await do(daemon, device, "said = [self.units.convert(0, 'celsius', 'fahrenheit'), self.options.i2c]")
    await daemon.reload(device.id)
    assert not is_there(pid) and await do(daemon, device, "said = self.state['setups']") == "2"
    assert "Tried: Set up" in caplog.text and "Tried: Torn down after 1" in caplog.text


@pytest.mark.parametrize(
    "code, message",
    [
        ("1/0", "ZeroDivisionError: division by zero"),
        ("raise ModuleError('No sensor')", "No sensor"),
        ("sys.exit(3)", "SystemExit: 3"),
        ("os._exit(3)", "Its process ended by itself (with 3)"),
        ("ctypes.string_at(0)", "Its process was ended by a segmentation fault"),
        ("said = 21.5", "measure() returns values by channel, such as {0: 21.5}, not float"),
        ("said = {0: 'x' * 2_000_000}", "What it returned: It's too long: 1953 kB, and 1024 kB is the most"),
        ("said = {0: -1000.0}", "Temperature: -1000 °F isn't a value it can have"),
    ],
)
async def test_whatever_goes_wrong_is_said_and_it_measures_again(daemon, add, code, message):
    once = f"if self.state.get('did'): said = {{0: 212.0}}\nelse:\n    self.state['did'] = True; {code}"
    device = await add(measure=once)
    with pytest.raises((ModuleError, ModuleFault)):
        await daemon.measure(device.id)
    status = daemon.status_of(device.id)
    assert status.state == ERROR and message in status.message and status.errors == 1
    assert await daemon.measure(device.id) == {0: 212.0} and status.state == RUNNING


async def test_one_that_hangs_is_ended_and_the_others_go_on(daemon, add):
    other = await add(period=0.1)
    hangs = await add(measure="self.state['pid'] = os.getpid()\nwhile True: pass")
    daemon._runners[hangs.id]._measure_timeout = 0.5
    with pytest.raises(ModuleError, match=r"measure\(\) didn't finish in 0.5 seconds, so its process was ended"):
        await daemon.measure(hangs.id)
    runner = daemon._runners[hangs.id]
    assert not runner.stuck and not is_there(runner._context.state["pid"])
    assert daemon.status_of(other.id).state == RUNNING and daemon.loop_delay < 0.5
    # Nothing is owed: it starts again as if nothing had been
    assert "pid" in await do(daemon, hangs, "said = dict(self.state)")


async def test_one_whose_process_ends_between_two_calls_is_in_error_until_it_measures(daemon, add):
    device = await add()
    await daemon.measure(device.id)
    os.kill(int(await do(daemon, device, "said = os.getpid()")), signal.SIGKILL)
    await eventually(lambda: daemon.status_of(device.id).state == ERROR)
    assert (
        "Its process was ended by the system, which may have run out of memory" in daemon.status_of(device.id).message
    )
    await daemon.measure(device.id)
    assert daemon.status_of(device.id).state == RUNNING


async def test_a_command_nobody_waits_for_still_has_its_time(daemon, add, monkeypatch):
    device = await add()
    await do(daemon, device, "")
    monkeypatch.setattr("mycodo.daemon.runner.COMMAND_TIMEOUT", 0.6)
    asking = asyncio.create_task(do(daemon, device, "time.sleep(60)"))
    await eventually(lambda: daemon._runners[device.id].stuck)
    asking.cancel()
    with pytest.raises(ModuleError, match="still busy"):
        await daemon.measure(device.id)
    await eventually(lambda: "do() didn't finish in 0.6 seconds" in daemon.status_of(device.id).message)
    assert await daemon.measure(device.id)


async def test_an_async_def_method_is_cancelled_and_its_process_goes_on(daemon, add, monkeypatch):
    monkeypatch.setattr(apart, "CANCEL_TIMEOUT", 0.3)
    waits, goes_on = await add("async_tried", way="waits"), await add("async_tried", way="goes on")
    assert await daemon.measure((await add("async_tried")).id) == {0: 21.5}
    pids = {device.id: int(await daemon.command(device.id, "pid", {})) for device in (waits, goes_on)}
    for device, message in ((waits, "in 0.3 seconds$"), (goes_on, "in 0.3 seconds, so its process was ended")):
        daemon._runners[device.id]._measure_timeout = 0.3
        with pytest.raises(ModuleError, match=message):
            await daemon.measure(device.id)
    assert is_there(pids[waits.id]) and not is_there(pids[goes_on.id])
    assert int(await daemon.command(waits.id, "pid", {})) == pids[waits.id]
    # What would hold up the daemon's own async def methods is refused here too
    with pytest.raises(ModuleError, match=r"self.bus.i2c\(\) is for a plain def method"):
        await daemon.measure((await add("async_tried", way="asks")).id)


async def test_stopping_lets_it_finish_and_ends_one_that_does_not(daemon, add, caplog):
    caplog.set_level(logging.INFO)
    listens = await add("listens")
    await eventually(lambda: daemon.latest([listens.measurements[0].id]))
    quick = await add(measure="time.sleep(0.3)", teardown="print('Torn down after a measurement')")
    hangs = await add(measure="self.state['pid'] = os.getpid()\nwhile True: pass", teardown="print('Never')")
    runners = [daemon._runners[device.id] for device in (listens, quick, hangs)]
    # The one that ends by itself last, or it could be over before the other has begun
    asked = [asyncio.create_task(daemon.measure(hangs.id))]
    await eventually(lambda: "pid" in runners[2]._context.state)
    asked.append(asyncio.create_task(daemon.measure(quick.id)))
    await eventually(lambda: all(runner.stuck for runner in runners))
    began = time.monotonic()
    await daemon.stop()
    assert time.monotonic() - began < 5 and [runner.status.state for runner in runners] == [STOPPED] * 3
    await asyncio.gather(*asked, return_exceptions=True)
    assert "Stopped as it was asked" in caplog.text and "Listens: Torn down" in caplog.text
    assert "Torn down after a measurement" in caplog.text and "Never" not in caplog.text
    assert "didn't return in 1 seconds after the device was stopped, so its process was ended" in caplog.text
    assert not is_there(runners[2]._context.state["pid"])


async def test_a_device_stopped_while_its_process_starts_leaves_none(daemon, add, service):
    device = await add(setup="time.sleep(0.2)")
    for _ in range(5):
        asking = asyncio.create_task(daemon.measure(device.id))
        await asyncio.sleep(0.02)
        await daemon.reload(device.id)
        with contextlib.suppress(ModuleError):
            await asking
    assert await daemon.measure(device.id)
    children = Path(f"/proc/{service.processes[0].pid}/task/{service.processes[0].pid}/children")
    await eventually(lambda: len(children.read_text().split()) == 1)


async def test_the_folder_of_a_deleted_device_goes_with_it(daemon, add, service):
    device, other = await add(), await add()
    for one in (device, other):
        await do(daemon, one, "open('kept', 'w').write('x')")
    assert len(list(service.state.glob("devices/*/kept"))) == 2
    daemon.devices.delete(device.id)
    await daemon.reload(device.id)
    assert len(list(service.state.glob("devices/*/kept"))) == 1
    # Deleted while the service didn't run: that's found out when it's connected to
    service.processes[0].kill()
    await eventually(lambda: daemon.status_of(other.id).state == ERROR)
    daemon.devices.delete(other.id)
    await daemon.reload(other.id)
    assert await daemon.measure((await add()).id)
    await eventually(lambda: not list(service.state.glob("devices/*/kept")))


async def test_a_service_that_ended_is_connected_to_again(daemon, add, service):
    first, second = await add(), await add()
    for device in (first, second):
        await daemon.measure(device.id)
    service.processes[0].kill()
    await eventually(lambda: daemon.status_of(first.id).state == daemon.status_of(second.id).state == ERROR)
    assert await daemon.measure(first.id) and await daemon.measure(second.id)
    assert len(service.processes) == 2


async def test_a_service_that_keeps_ending_is_waited_for_longer_each_time(service):
    async def none():
        return []

    modules = Modules(service.path, none)
    for _ in range(2):
        process = await modules.start("a")
        service.processes[-1].kill()
        assert "ended" in await process.ended
        process.connection.close()
    with pytest.raises(ServiceError, match="again and again: it's tried again in 4 s"):
        await modules.start("a")
    modules.close()
    with pytest.raises(ServiceError, match="stopping"):
        await modules.start("a")
    with pytest.raises(ServiceError, match="isn't set up on this system"):
        await Modules(service.path.with_name("none"), none).start("a")


@pytest.mark.parametrize("meanwhile", ["connecting", "looking up"])
async def test_nothing_is_looked_up_once_the_daemon_has_stopped(service, monkeypatch, meanwhile):
    looked_up, loop = [], asyncio.get_running_loop()
    connect = loop.sock_connect

    async def connected(*given):
        await connect(*given)
        if meanwhile == "connecting":
            modules.close()

    async def environments():
        modules.close()
        return []

    async def devices():
        looked_up.append("devices")
        return []

    monkeypatch.setattr(loop, "sock_connect", connected)
    modules = Modules(service.path, devices, environments)
    with pytest.raises(ServiceError, match="stopping"):
        await modules.start("a")
    # The daemon's database is closed by then
    assert not looked_up


async def test_a_file_that_changed_is_not_run_as_another(daemon, add):
    device = await add()
    path = daemon.registry.get("input", "tried").path
    path.write_text(TRIED.replace('"Tried"', '"Another"'))
    with pytest.raises(ModuleError, match="Its file has changed since Mycodo read it"):
        await daemon.measure(device.id)
    path.write_text("import nothing_like_it\n" + TRIED)
    with pytest.raises(Exception, match="imports nothing_like_it at the top, which isn't installed"):
        await daemon.measure(device.id)
    assert "nothing_like_it" in daemon.status_of(device.id).message


async def test_one_that_declares_something_else_each_time_is_told_what(daemon, registry, write_module, add):
    text = TRIED.replace('"tried"', '"differs"').replace('"name": "Tried"', '"name": f"Tried {time.time()}"')
    registry.add_file(write_module(text, "differs.py"))
    with pytest.raises(ModuleError, match="has to be the same each time its file is read, and isn't: name"):
        await daemon.measure((await add("differs")).id)


async def test_the_time_it_is_made_to_wait_is_not_its_calls(daemon, add, monkeypatch):
    for name, value in (("QUESTIONS", 100), ("QUESTIONS_AT_ONCE", 10), ("WAITED_MOST", 2.0)):
        monkeypatch.setattr(apart, name, value)
    device = await add(measure="for _ in range(100): self.store({0: 212.0})\nsaid = {0: 212.0}")
    await do(daemon, device, "")
    daemon._runners[device.id]._measure_timeout = 0.5
    began = time.monotonic()
    assert await daemon.measure(device.id) == {0: 212.0} and time.monotonic() - began > 1
    # One that never ends is ended all the same
    without_end = await add(measure="while True: self.latest('x')")
    await do(daemon, without_end, "")
    daemon._runners[without_end.id]._measure_timeout = 0.5
    with pytest.raises(ModuleError, match=r"0.5 seconds, without the 2 it was made to wait .*, so its process was en"):
        await daemon.measure(without_end.id)


async def test_one_whose_process_keeps_ending_is_started_later_each_time(daemon, add, monkeypatch):
    monkeypatch.setattr(apart, "AGAIN_AFTER", 0.5)
    # Counts its processes: more than one measurement can fit into the life of one
    counts = "self.state['n'] = self.state.get('n', 0) + 1"
    ends = "said = {0: 212.0}\nthreading.Timer(0.05, os._exit, [3]).start()"
    device = await add(setup=counts, measure=ends, period=0.2)
    context = daemon._runners[device.id]._context
    await eventually(lambda: "3 times in a row): the next is started after 1 s" in daemon.status_of(device.id).message)
    again_at = daemon._runners[device.id]._calls._again_at
    with pytest.raises(ModuleError, match="Its process ended 3 times in a row: the next is started in "):
        await do(daemon, device, "")
    assert context.state["n"] == 3
    await eventually(lambda: context.state["n"] == 4)
    assert asyncio.get_running_loop().time() >= again_at
    # One that ran for long enough begins anew
    monkeypatch.setattr(apart, "EARLY", 0)
    await eventually(lambda: context.state["n"] >= 7)


async def test_one_whose_process_ends_while_its_file_is_read_is_started_later_each_time(daemon, add, monkeypatch):
    monkeypatch.setattr(apart, "AGAIN_AFTER", 30)
    device = await add()
    daemon.registry.get("input", "tried").path.write_text("import os\nos._exit(3)\n")
    for said in ("ended by itself", "ended by itself", "ended 2 times in a row: the next is started in 30 s"):
        with pytest.raises(ModuleError, match=said):
            await daemon.measure(device.id)


async def test_what_it_keeps_is_its_own(daemon, add, monkeypatch):
    monkeypatch.setattr(questions, "STATE_MOST", 1000)
    device = await add()
    assert (
        await do(daemon, device, "self.state['a'] = [1, {'b': 2}]; del self.state['a']; said = len(self.state)") == "0"
    )
    state = daemon._runners[device.id]._context.state
    state["hold:x"] = 1
    for key in ("hold:x", "run:x", "override:x"):
        with pytest.raises(ModuleError, match="that's Mycodo's"):
            await do(daemon, device, f"self.state['{key}'] = 2")
    for _ in range(3):
        # The same one again isn't more
        await do(daemon, device, "self.state['long'] = 'x' * 900")
    with pytest.raises(ModuleError, match="saved state can be"):
        await do(daemon, device, "self.state['longer'] = 'x' * 200")
    assert set(state) == {"hold:x", "long"}
    await daemon.reload(device.id)
    assert await do(daemon, device, "said = list(self.state)") == "['long']"


async def test_it_reads_past_values_and_switches_outputs(daemon, add, monkeypatch):
    relay = daemon.devices.add("output", "relay")
    daemon.devices.update(relay.id, enabled=True)
    await daemon.reload(relay.id)
    device = await add()
    await daemon.measure(device.id)
    await daemon.writer.flush()
    channel, measurement = relay.channels[0].id, device.measurements[0].id
    await eventually(lambda: daemon._channel_state(channel) == "off")
    switch = f"said = (self.outputs.set('{channel}', 'on').state, self.outputs.state('{channel}'))"
    assert await do(daemon, device, switch) == "('done', 'on')"
    past = f"said = [value for _, value in self.history('{measurement}', {{}})]"
    assert await do(daemon, device, past.format("datetime.now(UTC) - timedelta(hours=1)")) == "[100.0]"
    for since in ("'-1h) |> drop('", "None"):
        with pytest.raises(ModuleFault, match="TypeError: history"):
            await do(daemon, device, past.format(since))
    monkeypatch.setattr(questions, "POINTS_MOST", 0)
    with pytest.raises(ModuleError, match="more than 0 values"):
        await do(daemon, device, past.format("datetime.now(UTC) - timedelta(hours=1)"))


async def test_the_bus_and_the_pins_it_had_are_free_when_its_process_ends(daemon, add, monkeypatch):
    # As the kernel does when nothing changes on the pin
    monkeypatch.setattr(PlayedLine, "edges", lambda self, timeout: time.sleep(timeout) or [])
    i2c = {"bus": 1, "address": "0x48"}
    device = await add(i2c=i2c, pin="GPIO17", setup="self.sensor = self.bus.i2c(); self.sensor.write(b'\\x01')")
    other = await add(i2c=i2c, pin="GPIO17")
    read = "said = self.bus.i2c().read(2)"
    waits = "self.pin = self.bus.input_pin(edges=True); self.pin.edges({})"
    with pytest.raises(Exception, match="number of seconds, not nan"):
        await do(daemon, device, waits.format("float('nan')"))
    hold = (
        "threading.Thread(target=self.pin.edges).start(); time.sleep(0.2)\n"
        "self.held = self.sensor.held(); self.held.__enter__(); said = 1"
    )
    assert await do(daemon, device, hold) == "1"
    taking = asyncio.create_task(do(daemon, other, read))
    with pytest.raises(ModuleError, match="GPIO17 is used by Tried"):
        await do(daemon, await add(pin="GPIO17"), "self.bus.input_pin()")
    assert not taking.done()
    with pytest.raises(ModuleError, match="with 1"):
        await do(daemon, device, "os._exit(1)")
    assert await taking and await do(daemon, other, "said = self.bus.input_pin(edges=True).edges(0.01)") == "[]"


async def test_a_serial_port_is_one_devices_until_its_process_ends(daemon, add):
    far, near = os.openpty()
    uart = {"device": os.ttyname(near), "baud": 9600}
    device, other = await add(uart=uart, setup="self.port = self.bus.uart()"), await add(uart=uart)
    await do(daemon, device, "self.port.write(b'R')")
    assert os.read(far, 10) == b"R"
    os.write(far, b"21.5\r")
    assert await do(daemon, device, "said = self.port.read_until(b'\\r')") == "b'21.5\\r'"
    with pytest.raises(ModuleError, match="Another device of Mycodo's"):
        await do(daemon, other, "self.bus.uart()")
    for wrong in ("'x'", "True", "-1", "10**6"):
        with pytest.raises(Exception, match="A serial port can't do that"):
            await do(daemon, device, f"self.port._guest.ask('uart', self.port._number, 'read', {wrong}, 1)")
    with pytest.raises(Exception, match="with an option of type uart"):
        await do(daemon, device, "from types import SimpleNamespace as S; self.bus.uart(S(device='/etc/x', baud=1))")
    # A wait doesn't keep the port once its process is gone
    pid = int(await do(daemon, device, "said = os.getpid()"))
    waiting = asyncio.create_task(do(daemon, device, "self.port.read(1, 30)"))
    await asyncio.sleep(0.3)
    os.kill(pid, signal.SIGKILL)
    with pytest.raises(ModuleError):
        await waiting

    async def takes_it() -> bool:
        with contextlib.suppress(ModuleError):
            return await do(daemon, other, "said = self.bus.uart().baud") == "9600"
        return False

    async with asyncio.timeout(5):
        while not await takes_it():
            await asyncio.sleep(0.1)
    os.close(far)
    os.close(near)


async def test_a_bus_that_is_held_too_long_is_taken_from_it(daemon, add, monkeypatch):
    monkeypatch.setattr(questions, "HOLD_MOST", 0.3)
    i2c = {"bus": 1, "address": "0x48"}
    device, other = await add(i2c=i2c), await add(i2c=i2c)
    holds = (
        "sensor = self.bus.i2c()\nwith sensor.held():\n    with sensor.held(): sensor.read(1)\n    time.sleep(3)\n"
        "    try: sensor.read(1)\n    except ModuleError as error: said = str(error)\nsensor.read(1)"
    )
    for one in (device, other):
        await do(daemon, one, "")
    holding = asyncio.create_task(do(daemon, device, holds))
    await eventually(lambda: daemon._runners[device.id]._calls._guest._questions._held)
    began = time.monotonic()
    await do(daemon, other, "self.bus.i2c().read(1)")
    assert time.monotonic() - began < 2
    assert "have had their turn" in await holding


async def test_one_that_asks_without_end_is_slowed_down(daemon, add, monkeypatch, caplog):
    monkeypatch.setattr(apart, "QUESTIONS_AT_ONCE", 20)
    monkeypatch.setattr(apart, "LINES_AT_ONCE", 10)
    monkeypatch.setattr(apart, "LINES", 5)
    device = await add()
    asks = "began = time.monotonic()\nfor _ in range(120): self.latest('x')\nsaid = time.monotonic() - began"
    # 120 at 200 a second, less the 20 at once
    assert 0.4 < float(await do(daemon, device, asks)) < 3
    await do(daemon, device, "for one in range(60): print('Line', one)")
    await asyncio.sleep(0.5)
    await do(daemon, device, "print('The last')")
    assert 10 <= caplog.text.count("Tried: Line") < 30
    assert "lines of its log were left out: more than 5 a second" in caplog.text and "The last" in caplog.text
    # What it says is wrong is a line too, and so is a value that can't be. The page has the last one.
    await daemon.measure(device.id)
    caplog.clear()
    await do(daemon, device, "for one in range(60): self.problem(f'Wrong {one}'); self.store({0: 999, 1: 'x'})")
    await eventually(lambda: "Wrong 59" in daemon.status_of(device.id).message)
    assert len(caplog.records) < 30


async def test_what_one_sends_in_one_go_doesnt_hold_up_the_rest(daemon, add, monkeypatch):
    device = await add()
    told = apart.Guest._told
    # The time spent on reading before each turn of the rest: the reading alone, whatever else the computer is doing
    turns = [0.0]

    def slowly(self, what, given):
        # As with a log that takes its time, on a slow system
        time.sleep(0.002)
        turns[-1] += 0.002
        told(self, what, given)

    monkeypatch.setattr(apart.Guest, "_told", slowly)

    async def tick():
        while True:
            await asyncio.sleep(0)
            if turns[-1]:
                turns.append(0.0)

    ticking = asyncio.ensure_future(tick())
    # Within what it can say at once, so nothing makes it wait: 400 lines are about 0.8 seconds of reading
    await do(daemon, device, "for one in range(400): self.log.warning('x' * 500)")
    await asyncio.sleep(0.3)
    ticking.cancel()
    assert sum(turns) > 0.7 and max(turns) < 0.1, max(turns)


async def test_threads_that_wait_for_edges_leave_room_for_the_rest(daemon, add, monkeypatch):
    monkeypatch.setattr(questions, "EDGES_MOST", 2)
    device = await add(pin="GPIO17")
    waits = (
        "pin = self.bus.input_pin(edges=True)\n"
        "for _ in range(2): threading.Thread(target=pin.edges, daemon=True).start()\ntime.sleep(0.5)\n"
        "try: pin.edges()\nexcept ModuleError as error: said = str(error)"
    )
    assert await do(daemon, device, waits) == "2 threads of a module can wait for edges at the same time, not more"
    assert await daemon.measure(device.id)


async def test_a_pin_whose_call_returned_late_can_be_had_again(daemon, add, monkeypatch):
    monkeypatch.setattr(questions, "FINISH_TIMEOUT", 0.1)
    device = await add(pin="GPIO17")
    await do(daemon, device, "")
    asked = daemon._runners[device.id]._calls._guest._questions
    returns, real = threading.Event(), asked._ask_a_pin
    monkeypatch.setattr(asked, "_ask_a_pin", lambda *given: (returns.wait(10), real(*given))[1])
    asked._with_pins["pin"] = asked._ask_a_pin
    late = "threading.Timer(0.3, os._exit, [3]).start()\nself.bus.input_pin().read()"
    with pytest.raises(ModuleError, match="ended by itself"):
        await do(daemon, device, late)
    with pytest.raises(ModuleError, match="hasn't returned yet"):
        await do(daemon, device, "")
    returns.set()
    await eventually(lambda: not daemon._runners[device.id].stuck)
    assert await do(daemon, device, "said = self.bus.input_pin().name") == "GPIO17"


@pytest.mark.parametrize(
    "sent",
    [
        "b'\\xff\\xff\\xff\\xff'",
        "b'\\x00\\x00\\x00\\x02hi'",
        "wire.pack({'done': 77, 'value': 1})",
        "wire.pack({'ask': [], 'what': 'store', 'given': []})",
        "wire.pack({'ask': 1, 'what': 'store', 'given': 5})",
        "wire.pack({'tell': 'everything', 'given': []})",
        "wire.pack({'tell': 'log', 'given': [1]})",
        "wire.pack([1])",
        "wire.pack({'said': 1})",
    ],
)
async def test_one_that_sends_what_makes_no_sense_is_ended(daemon, add, sent):
    device = await add()
    send = f"from mycodo.isolation import wire\nself._context._guest._connection.sendall({sent})\ntime.sleep(20)"
    with pytest.raises(ModuleError, match="sent something that makes no sense, so it was ended"):
        await do(daemon, device, send)
    assert await daemon.measure(device.id)


async def test_what_there_is_not_to_ask_for_is_refused(daemon, add):
    device = await add(pin="GPIO17", i2c={"bus": 1, "address": "0x48"})
    ask = "self.bus.i2c(); self.bus.output_pin(); said = self._context._guest.ask({})"
    for asked, message in (
        ("'__class__'", "nothing called __class__"),
        ("'state.clear', 'a'", "nothing called state.clear"),
        ("'pin', 2, '__init__'", "GPIO17 can't do that"),
        ("'pin', 9, 'set', True", "let go of"),
        ("'i2c.transfer', 1, b'', 10**9", "8192 bytes at most"),
        ("'i2c.transfer', 9, b'', 1", "no such I2C device"),
        ("'store'", "missing"),
    ):
        with pytest.raises((ModuleError, ModuleFault), match=message):
            await do(daemon, device, ask.format(asked))
        await daemon.reload(device.id)


async def test_one_that_does_not_read_is_ended(daemon, add, monkeypatch):
    monkeypatch.setattr(apart, "SEND_TIMEOUT", 0.5)
    device = await add(setup="self.state['long'] = 'x' * 900_000")
    deaf = (
        "from mycodo.isolation import wire\nguest = self._context._guest\nguest._take = lambda _: time.sleep(60)\n"
        "for number in range(200): guest._send({'ask': number, 'what': 'i2c.transfer', 'given': [1, b'', 8192]})\n"
        "time.sleep(20)"
    )
    # Its own answers are short, so what's sent to it is made long
    monkeypatch.setattr(questions.Questions, "answer", _long)
    with pytest.raises(ModuleError, match="didn't read what it was sent for 0.5 seconds, so it was ended"):
        await do(daemon, device, deaf)


async def _long(self, what, given, on_a_loop):
    return "x" * 500_000


async def test_without_the_service_it_is_not_run(database, registry, store, tmp_path, write_module):
    registry.add_file(write_module(TRIED, "tried.py"))
    daemon = Daemon(database, registry, store)
    device = daemon.devices.add("input", "tried")
    daemon.devices.update(device.id, enabled=True)
    await daemon.start()
    assert "can't be run on this system" in daemon.status_of(device.id).message
    await daemon.stop()


@pytest.mark.skipif("MYCODO_TEST_MODULES_SOCKET" not in os.environ, reason="The service for modules isn't set up here")
async def test_with_the_service_as_systemd_runs_it(database, registry, store, write_module, caplog):
    caplog.set_level(logging.INFO)
    registry.add_file(write_module(TRIED, "tried.py"))
    path = Path(os.environ["MYCODO_TEST_MODULES_SOCKET"])
    daemon = Daemon(database, registry, store, stop_timeout=1, modules_socket=path)
    device = daemon.devices.add("input", "tried", options={"teardown": "print('Torn down by', os.getuid())"})
    daemon.devices.update(device.id, enabled=True)
    await daemon.start()
    try:
        assert await daemon.measure(device.id) == {0: 212.0, 1: 55.0}
        user = await do(daemon, device, "open('kept', 'w').write('x'); said = os.getuid()")
        assert FIRST_ID <= int(user) < FIRST_ID + 5000
        with pytest.raises(ModuleError, match="segmentation fault"):
            await do(daemon, device, "ctypes.string_at(0)")
        assert await do(daemon, device, "said = (os.getuid(), os.path.exists('kept'))") == f"({user}, True)"
        await daemon.reload(device.id)
        assert f"Torn down by {user}" in caplog.text
        daemon.devices.delete(device.id)
        await daemon.reload(device.id)
    finally:
        await daemon.stop()


async def test_a_module_says_that_a_value_came_late(daemon, add, monkeypatch):
    seen = []
    monkeypatch.setattr(
        daemon, "_publish_points", lambda device, points, late: seen.append((points[0].value, late, points[0].time))
    )
    device = await add()
    then = "datetime(2026, 12, 1, tzinfo=UTC)"
    await do(
        daemon,
        device,
        f"self.store({{1: 50}}, {then}, late=True); self.store({{1: 51}}, {then}); self.store({{1: 52}})",
    )
    await eventually(lambda: len(seen) == 3)
    assert [(value, late) for value, late, _ in seen] == [(50.0, True), (51.0, False), (52.0, False)]
    assert seen[0][2] == datetime(2026, 12, 1, tzinfo=UTC)


async def test_one_thats_tried_before_its_added_has_a_process_of_its_own_too(daemon, write_module, registry):
    tried, device = await daemon.try_input("tried", {"measure": "said = {0: 212.0, 1: float(os.getpid())}"})
    assert tried.works and tried.values[device.measurements[0].id] == 100.0
    pid = int(tried.values[device.measurements[1].id])
    assert pid != os.getpid() and not is_there(pid)
    tried, _ = await daemon.try_input("tried", {"measure": "raise ModuleError('No sensor')"})
    assert (tried.works, tried.said) == (False, "No sensor")
    assert daemon.devices.all() == []


async def test_what_there_is_to_choose_from_is_looked_for_in_a_process_too(daemon, write_module, registry):
    finds = TRIED.replace('"id": "tried"', '"id": "finds"').replace(
        '"label": "Setup"}', '"label": "Setup", "finds": True}'
    )
    finds += """
    @classmethod
    def find(cls, option):
        if option != "setup":
            raise ModuleError("Nothing")
        return [(str(os.getpid()), "This process")]
"""
    registry.add_file(write_module(finds, "finds.py"))
    assert registry.problems == {}
    ((found),) = await daemon.find("input", "finds", "setup")
    assert found["label"] == "This process" and int(found["value"]) != os.getpid()
