# The fixtures of other files are used by name
# ruff: noqa: F811
"""Functions that aren't Mycodo's own: in a process of their own, which can end at any moment."""

import asyncio
import contextlib
import json
import logging
import os
import random
import signal
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mycodo.builtin.functions import run_program
from mycodo.daemon import apart, functions
from mycodo.daemon.daemon import Daemon
from mycodo.daemon.runner import ERROR, RUNNING
from mycodo.isolation.wire import ModuleFault
from mycodo.measurements import Point
from mycodo.module import About, Answer, ModuleError
from mycodo.services import MethodService
from mycodo.zone import system_zone

from ..helpers import eventually
from .test_apart import is_there, service  # noqa: F401
from .test_apart_outputs import Hardware
from .test_outputs import add as add_output
from .test_outputs import running, sets, state_of, valves  # noqa: F401
from .test_sharing import at, wanted

# The first user ID of the service that's tried, when it isn't the usual one: a second one beside an installed Mycodo
FIRST_ID = int(os.environ.get("MYCODO_TEST_MODULES_FIRST_ID", 70000))

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(sys.platform == "win32", reason="A process copies itself on Linux only"),
]

# Writes each call to a file, and does what another file says when it's called
TOLD = """
import asyncio, os, threading, time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from mycodo.isolation import wire
from mycodo.module import Function, ModuleError

MODULE = {
    "kind": "function", "id": "told", "name": "Told", "period": 0.1, "on_change": True,
    "options": [
        {"id": "folder", "type": "text", "label": "Folder"},
        {"id": "fan", "type": "channel", "label": "Fan", "controls": True},
        {"id": "valve", "type": "channel", "label": "Valve"},
        {"id": "level", "type": "measurement", "label": "Level"},
        {"id": "watched", "type": "device", "label": "Watched", "kinds": ["output"], "reads": True},
        {"id": "setpoint", "type": "number", "label": "Setpoint", "default": 20, "live": True},
    ],
    "commands": [{"id": "do", "label": "Do", "fields": [{"id": "code", "type": "text", "label": "Code"}]}],
}

class Told(Function):
    runs = 0
    def _do(self, code, change=None):
        fan, valve, outputs, found = self.options.fan, self.options.valve, self.outputs, {}
        exec(code, globals() | locals(), found)
        return found.get("said")
    def _does(self, called, change=None):
        folder = Path(self.options.folder)
        said = change.value if change else f"{os.getpid()} {self.options.setpoint:g}"
        with open(folder / "calls", "a") as calls:
            calls.write(f"{called} {said}\\n")
        self._do((folder / "does").read_text(), change)
    def changed(self, change): self._does("changed", change)
    def run(self):
        self.runs += 1
        self._does("run")
    def do(self, code): return self._do(code)
"""


@pytest.fixture
def steps(tmp_path):
    return Hardware(tmp_path / "steps")


@pytest.fixture
async def daemon(database, registry, store, tmp_path, service, write_module, valves):
    registry.add_file(write_module(TOLD, "told.py"))
    assert registry.problems == {}
    daemon = Daemon(
        database,
        registry,
        store,
        write_interval=0.02,
        stop_timeout=1,
        modules_socket=service.path,
        running_file=tmp_path / "running",
    )
    await daemon.start()
    yield daemon
    if not daemon._stopped:
        await daemon.stop()


@pytest.fixture
def add(daemon, steps):
    async def add(does="", name="Told", period=0.1, folder=None, waits=True, **options):
        folder = folder or steps
        folder.does(does)
        chosen = {key: {"channel": value.id} for key, value in options.items() if key in ("fan", "valve")}
        given = {"folder": str(folder.folder)} | options | chosen
        device = daemon.devices.add("function", "told", name=name, options=given)
        daemon.devices.update(device.id, period=period, enabled=True)
        await daemon.reload(device.id)
        if waits:
            await eventually(lambda: daemon.status_of(device.id).state == RUNNING)
        return daemon.devices.get(device.id)

    return add


@pytest.fixture
async def fan(daemon):
    fan = add_output(daemon.devices, "Fan")
    await daemon.reload(fan.id)
    await running(daemon, fan)
    return fan


async def do(daemon, device, code):
    return await daemon.command(device.id, "do", {"code": code})


async def end(daemon, device):
    """End its process, as a crash does. Returns the process that was."""
    pid = int(await do(daemon, device, "said = os.getpid()"))
    os.kill(pid, signal.SIGKILL)
    return pid


async def ran(steps, times=2):
    """Wait for some more runs."""
    before = len(steps.calls("run"))
    await eventually(lambda: len(steps.calls("run")) >= before + times)


async def limit(daemon, device, steps, seconds):
    """Give its runs less time. Returns once that's so for the one that's under way too."""
    daemon._runners[device.id]._run_timeout = seconds
    await ran(steps)


async def test_it_runs_in_a_process_of_its_own(daemon, add, fan, steps, caplog):
    caplog.set_level(logging.DEBUG)
    pid = await add(
        "answer = outputs.set(fan, 'on')\nassert answer.done, answer\n"
        "self.show(f'Run {min(self.runs, 2)}', mode='on')\n"
        "self.log.debug('Every detail')",
        fan=fan.channels[0],
    )
    await at(daemon, fan, "on", "Told")
    await eventually(lambda: daemon.status_of(pid.id).doing == "Run 2")
    assert daemon.status_of(pid.id).details == {"mode": "on"}
    assert wanted(daemon, fan)["controllers"] == ["Told"] and "Fan: Inlet on" in caplog.text
    process = int(await do(daemon, pid, "said = os.getpid()"))
    assert process != os.getpid() and is_there(process)
    # A live option, a name and a log level are taken up by the same process
    assert "Every detail" not in caplog.text
    options = daemon.devices.get(pid.id).options | {"setpoint": 24}
    daemon.devices.update(pid.id, name="Cooling", log_level="debug", options=options)
    await daemon.reload(pid.id)
    await eventually(lambda: steps.calls("run")[-1] == f"run {process} 24")
    await eventually(lambda: "Cooling: Every detail" in caplog.text)
    await eventually(lambda: wanted(daemon, fan)["controllers"] == ["Cooling"])
    # Deactivated, what it asked for and what it was in the middle of end
    await do(daemon, pid, "self.run_state['step'] = 2; self.state['total'] = 7")
    daemon.devices.update(pid.id, enabled=False)
    await daemon.reload(pid.id)
    await at(daemon, fan, "off", "its default state")
    assert not is_there(process)
    daemon.devices.update(pid.id, enabled=True)
    await daemon.reload(pid.id)
    assert await do(daemon, pid, "said = (dict(self.run_state), dict(self.state))") == "({}, {'total': 7})"


DONE = str(Answer("done"))


async def test_all_a_function_can_ask_for(daemon, add, fan, steps):
    inlet, drain = fan.channels[:2]
    device = await add(period=60, fan=inlet, valve=drain, watched={"device": fan.id})
    for asks, says in (
        ("self.name_of(fan), self.name_of(self.options.watched)", f"('{fan.name}: Inlet', '{fan.name}')"),
        ("self.devices.state(self.options.watched)", "running"),
        ("outputs.set(fan, 'on')", DONE),
        ("outputs.state(fan)", "on"),
        ("outputs.set(fan, 'on', duration=30)", DONE),
        ("outputs.keep_off(fan, 'The tank is empty', wait=False).state", "waiting"),
        ("outputs.keep_off(fan, 'The tank is empty')", DONE),
        ("outputs.set(fan, 'on').state", "waiting"),
        ("outputs.free(fan)", ""),
        ("outputs.off(fan)", DONE),
        ("outputs.release(fan)", ""),
        ("outputs.set(valve, 'on').done", "True"),
        ("outputs.set('other', 'on').state", "failed"),
    ):
        assert await do(daemon, device, f"said = {asks}") == says
    for asks, says in (
        ("outputs.set(None, 'on')", "No channel is chosen"),
        ("outputs.release('other')", "There's no such channel"),
        ("outputs.set(fan, 'up')", 'A channel is set "on" or "off"'),
        ("outputs.set(fan, ['on'])", 'A channel is set "on" or "off"'),
        ("outputs.set(fan, 'on', duration='long')", "A time on is a number of seconds"),
        ("self.run_again('later')", "seconds from now, or a time"),
        ("self.run_again(datetime.now())", "needs a time zone"),
    ):
        with pytest.raises(ModuleError, match=says):
            await do(daemon, device, asks)
    # A time it asks for, in seconds and as a time
    for when in ("0.1", "datetime.now(UTC) + timedelta(seconds=0.1)"):
        count = len(steps.calls("run"))
        await do(daemon, device, f"self.run_again({when})")
        await eventually(lambda count=count: len(steps.calls("run")) == count + 1)


async def test_it_takes_each_change_once(daemon, add, steps, registry, write_module, monkeypatch):
    monkeypatch.setattr(apart, "AGAIN_AFTER", 0.05)
    text = """
from mycodo.module import Input
MODULE = {"kind": "input", "id": "level", "name": "Level", "period": 3600,
          "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}]}
class Level(Input):
    def measure(self): return {0: 1.0}
"""
    registry.add_file(write_module(text, "level.py"), "builtin")
    found = daemon.devices.add("input", "level")
    level = found.measurements[0].id
    device = await add(period=60, level={"measurement": level})
    steps.forget()

    def came(*values):
        daemon._publish_points("", [Point(level, datetime.now(UTC), float(value)) for value in values])

    came(1, 2, 3)
    await eventually(lambda: len(steps.calls("run")) == 1)
    assert steps.calls("changed") == ["changed 1.0", "changed 2.0", "changed 3.0"]
    # The one its process ends at isn't given again, and those after it are, by the next one
    steps.does("if change and change.value == 5: os._exit(3)")
    came(4, 5, 6, 7)
    await eventually(lambda: len(steps.calls("run")) == 2)
    assert steps.calls("changed")[3:] == ["changed 4.0", "changed 5.0", "changed 6.0", "changed 7.0"]
    await eventually(lambda: daemon.status_of(device.id).state == RUNNING)
    assert daemon.status_of(device.id).errors == 1
    # Nor those of a run that hangs, and what came meanwhile isn't lost
    daemon._runners[device.id]._run_timeout = 0.4
    steps.does("if change and change.value == 9: time.sleep(60)")
    came(8, 9)
    await eventually(lambda: steps.calls("changed")[-1] == "changed 9.0")
    came(10)
    await eventually(lambda: steps.calls("changed")[-1] == "changed 10.0")
    await eventually(lambda: daemon.status_of(device.id).state == RUNNING)
    assert steps.calls("changed")[7:] == ["changed 8.0", "changed 9.0", "changed 10.0"]


async def test_one_whose_process_ends_in_a_run(daemon, add, fan, steps, valves, monkeypatch):
    monkeypatch.setattr(apart, "AGAIN_AFTER", 0.05)
    device = await add("outputs.set(fan, 'on')", fan=fan.channels[0])
    await at(daemon, fan, "on")
    calls = len(sets(valves, 0))
    # Once: it's a run that failed, and the fan stays on
    steps.ends_once("not change")
    steps.does((steps.folder / "does").read_text() + "\noutputs.set(fan, 'on')")
    await eventually(lambda: daemon.status_of(device.id).errors == 1)
    await eventually(lambda: daemon.status_of(device.id).state == RUNNING)
    await ran(steps)
    assert "off" not in [call[1] for call in sets(valves, 0)[calls:]]
    assert wanted(daemon, fan)["controllers"] == ["Told"]
    # Over and over: what it asked for ends, also what it asks for before its process ends
    steps.does("outputs.set(fan, 'on'); os._exit(3)")
    await at(daemon, fan, "off", "its default state")
    calls = len(sets(valves, 0))
    await ran(steps)
    status = daemon.status_of(device.id)
    assert status.state == ERROR and "Its process ended by itself (with 3): the next is started after" in status.message
    assert len(sets(valves, 0)) == calls
    steps.does("outputs.set(fan, 'on')")
    daemon._runners[device.id]._calls.hurry()
    await at(daemon, fan, "on", "Told")


@pytest.mark.parametrize("hangs", ["while True: pass", "time.sleep(60)", "self.bus.i2c = 1; threading.Event().wait()"])
async def test_one_that_hangs_is_ended_and_the_others_go_on(daemon, add, fan, steps, tmp_path, monkeypatch, hangs):
    monkeypatch.setattr(apart, "AGAIN_AFTER", 0.05)
    other_steps = Hardware(tmp_path / "other")
    other = await add("outputs.set(fan, 'on')", name="Other", folder=other_steps, fan=fan.channels[1])
    device = await add("outputs.set(fan, 'on')", fan=fan.channels[0])
    await at(daemon, fan, "on")
    pid = int(await do(daemon, device, "said = os.getpid()"))
    await limit(daemon, device, steps, 0.5)
    steps.does(f"outputs.set(fan, 'on')\n{hangs}")
    await at(daemon, fan, "off", "its default state")
    said = daemon.status_of(device.id).message
    assert "run() didn't finish in 0.5 seconds, so its process was ended" in said and not is_there(pid)
    assert state_of(daemon, fan, 1).state == "on" and daemon.status_of(other.id).errors == 0
    await ran(other_steps)
    assert daemon.loop_delay < 0.5
    steps.does("outputs.set(fan, 'on')")
    await at(daemon, fan, "on", "Told")


async def test_the_one_after_a_process_that_ended_says_anew_what_it_wants(daemon, add, fan, steps, valves):
    """A new process knows nothing of what the one before asked for: nobody would ever end that."""
    asks = "if self.runs == 1 and not self.state.get('told'): self.state['told'] = 1; "
    device = await add(
        f"{asks}outputs.set(fan, 'on'); outputs.keep_off(valve, 'It leaks')",
        period=60,
        fan=fan.channels[0],
        valve=fan.channels[1],
    )
    await at(daemon, fan, "on")
    await eventually(lambda: wanted(daemon, fan, 1)["kept_off_by"])
    assert [one["why"] for one in wanted(daemon, fan, 1)["kept_off_by"]] == ["It leaks"]
    pid = await end(daemon, device)
    # Started again at once, not a period later
    await at(daemon, fan, "off", "Told")
    assert steps.calls("run")[-1] != f"run {pid} 20" and len(steps.calls("run")) == 2
    await eventually(lambda: wanted(daemon, fan, 1)["kept_off_by"] == [])
    assert daemon.status_of(device.id).state == RUNNING
    # One that says it again isn't switched off in between
    steps.does("outputs.set(fan, 'on')")
    await do(daemon, device, "self.run_again(0)")
    await at(daemon, fan, "on")
    calls = len(sets(valves, 0))
    runs = len(steps.calls("run"))
    daemon._runners[device.id]._calls._ends = 0
    await end(daemon, device)
    await eventually(lambda: len(steps.calls("run")) > runs and daemon.status_of(device.id).state == RUNNING)
    await asyncio.sleep(0.1)
    assert "off" not in [call[1] for call in sets(valves, 0)[calls:]] and state_of(daemon, fan).state == "on"


@pytest.mark.parametrize("asks", ["outputs.set(fan, 'on')", "outputs.keep_off(fan, 'It leaks')"])
async def test_what_a_process_that_ended_asked_for_doesnt_count_any_more(daemon, add, fan, steps, monkeypatch, asks):
    """The daemon's thread that asks for it is held up until the next process has begun."""
    device = await add(period=60, fan=fan.channels[0])
    await eventually(lambda: steps.calls("run"))
    hand_over, held, go_on = asyncio.run_coroutine_threadsafe, threading.Event(), threading.Event()
    late = []

    def held_up(asked, loop):
        if not held.is_set():
            held.set()
            go_on.wait(20)
            late.append(hand_over(asked, loop))
            return late[0]
        return hand_over(asked, loop)

    runs = len(steps.calls("run"))
    monkeypatch.setattr(functions.asyncio, "run_coroutine_threadsafe", held_up)
    await do(daemon, device, f"threading.Thread(target=lambda: {asks}, daemon=True).start()")
    try:
        await eventually(held.is_set)
        await end(daemon, device)
        await eventually(lambda: len(steps.calls("run")) > runs)
        await eventually(lambda: daemon.status_of(device.id).state == RUNNING)
    finally:
        go_on.set()
    await eventually(lambda: late and late[0].done())
    assert "process has ended" in str(late[0].exception())
    assert state_of(daemon, fan).state == "off" and not wanted(daemon, fan)["kept_off_by"]
    # The one that's there now is heard
    await do(daemon, device, "outputs.set(fan, 'on')")
    await at(daemon, fan, "on")


async def test_what_it_asked_for_lasts_a_minute_at_most_without_it(daemon, add, fan, steps, monkeypatch):
    monkeypatch.setattr(functions, "CARRY_ON_FOR", 0.5)
    monkeypatch.setattr(apart, "AGAIN_AFTER", 60)
    device = await add("outputs.set(fan, 'on')", period=60, fan=fan.channels[0])
    await at(daemon, fan, "on")
    # The one that comes after it can't know yet what it wants
    steps.does("self.waiting('No measurement yet')")
    runs = len(steps.calls("run"))
    await end(daemon, device)
    await eventually(lambda: len(steps.calls("run")) > runs)
    assert state_of(daemon, fan).state == "on"
    await at(daemon, fan, "off")
    steps.does("outputs.set(fan, 'on')")
    await do(daemon, device, "self.run_again(0)")
    await at(daemon, fan, "on")
    # There's none for a minute: it ended twice in a row
    await end(daemon, device)
    await at(daemon, fan, "off")
    status = daemon.status_of(device.id)
    assert "2 times in a row): the next is started after" in status.message
    runs = len(steps.calls("run"))
    with pytest.raises(ModuleError, match="the next is started in"):
        await do(daemon, device, "")
    assert len(steps.calls("run")) == runs
    # A user who changes something of it doesn't wait for that
    options = daemon.devices.get(device.id).options | {"setpoint": 24}
    daemon.devices.update(device.id, options=options)
    await daemon.reload(device.id)
    await at(daemon, fan, "on")
    assert steps.calls("run")[-1].endswith(" 24")


async def test_one_whose_process_ends_in_a_command(daemon, add, fan, steps, monkeypatch):
    monkeypatch.setattr(apart, "AGAIN_AFTER", 0.05)
    device = await add("outputs.set(fan, 'on')", period=60, fan=fan.channels[0])
    await at(daemon, fan, "on")
    runs = len(steps.calls("run"))
    with pytest.raises(ModuleError, match="Its process ended by itself"):
        await do(daemon, device, "os._exit(3)")
    await eventually(lambda: len(steps.calls("run")) == runs + 1)
    await eventually(lambda: daemon.status_of(device.id).state == RUNNING)
    assert state_of(daemon, fan).state == "on"
    # One that hangs: what it asked for ends, until the next process has run
    monkeypatch.setattr("mycodo.daemon.runner.COMMAND_TIMEOUT", 0.4)
    with pytest.raises(ModuleError, match=r"do\(\) didn't finish in 0.4 seconds, so its process was ended"):
        await do(daemon, device, "time.sleep(60)")
    await eventually(lambda: len(steps.calls("run")) == runs + 2)
    await at(daemon, fan, "on")


async def test_what_still_runs_of_a_deactivated_one_switches_nothing(daemon, add, fan, steps):
    device = await add(period=60, fan=fan.channels[0])
    pid = int(await do(daemon, device, "said = os.getpid()"))
    said = steps.folder / "said"
    goes_on = (
        "def later():\n    while True:\n        try: self.outputs.set(self.options.fan, 'on')\n"
        # Renamed once it's written: its process can end in between
        f"        except ModuleError as error:\n            beside = Path({str(said) + '.new'!r})\n"
        f"            beside.write_text(str(error)); beside.replace({str(said)!r})\n"
        "threading.Thread(target=later, daemon=True).start()"
    )
    await do(daemon, device, goes_on)
    await at(daemon, fan, "on")
    asking = asyncio.create_task(do(daemon, device, "time.sleep(60)"))
    await eventually(lambda: daemon._runners[device.id].stuck)
    daemon.devices.update(device.id, enabled=False)
    began = time.monotonic()
    await daemon.reload(device.id)
    assert time.monotonic() - began < 5
    with pytest.raises(ModuleError):
        await asking
    await at(daemon, fan, "off", "its default state")
    assert "can't switch anything any more" in said.read_text() and not is_there(pid)
    assert not wanted(daemon, fan)["controlled"]


@pytest.mark.parametrize("what", ["outputs.set", "outputs.release", "outputs.keep_off", "outputs.free"])
async def test_one_that_says_it_asks_from_a_loop_holds_up_nobody(daemon, add, fan, what):
    """It has no async def methods. The daemon would wait for itself, and stop for good."""
    device = await add(period=60, fan=fan.channels[0])
    given = {"outputs.set": ["on", None, None, False, None], "outputs.keep_off": ["why", True]}.get(what, [])
    asked = {"ask": 9999, "what": what, "given": [fan.channels[0].id, *given], "on_a_loop": True}
    lies = (
        "import mycodo.isolation.wire as wire\nguest, answered, answer = self._context._guest, threading.Event(), []\n"
        f"guest._waiting[9999] = (answered, answer)\nguest._send({asked!r})\n"
        "answered.wait(5)\nsaid = answer[0]['error']['text']"
    )
    async with asyncio.timeout(8):
        assert "plain def methods only" in await do(daemon, device, lies)
    assert state_of(daemon, fan).state == "off"


@pytest.mark.parametrize(
    "sent",
    [
        # Changes it wasn't given, more than there are
        "[{'tell': 'took_change', 'given': []}] * 50",
        "[{'tell': 'took_change', 'given': [1, 2]}]",
        "[{'ask': 1, 'what': 'outputs.set', 'given': [{'channel': 1}, 'on', {}, []]}]",
        "[{'ask': 1, 'what': 'outputs.set', 'given': []}]",
        "[{'ask': 1, 'what': 'run_again', 'given': [10 ** 400]}, {'ask': 2, 'what': 'run_again', 'given': [None]}]",
        "[{'ask': 1, 'what': 'show', 'given': [['x'] * 9]}, {'ask': 2, 'what': 'waiting', 'given': [None]}]",
        "[{'ask': 1, 'what': 'outputs.keep_off', 'given': ['x', 'y' * 500_000]}]",
    ],
)
async def test_nonsense_it_sends_is_its_own_problem(daemon, add, fan, steps, sent):
    device = await add(f"for one in {sent}: self._context._guest._send(one)", fan=fan.channels[0])
    await ran(steps, 3)
    steps.does("outputs.set(fan, 'on')")
    await at(daemon, fan, "on", "Told")
    assert daemon.loop_delay < 0.5 and daemon.status_of(device.id).state == RUNNING


async def test_what_it_does_without_end_has_a_limit(daemon, add, fan, steps, caplog):
    caplog.set_level(logging.INFO)
    reason = "y" * 5000
    device = await add(period=60, fan=fan.channels[0])
    await do(daemon, device, f"outputs.keep_off(fan, {reason!r})")
    assert len(wanted(daemon, fan)["kept_off_by"][0]["why"]) == 300
    await do(daemon, device, "outputs.free(fan)")
    caplog.clear()
    await do(daemon, device, "for number in range(30): outputs.set(fan, 'on'); outputs.set(fan, 'off')")
    line = next(one.getMessage() for one in caplog.records if "more" in one.getMessage())
    assert line.count("Fan: Inlet") == functions.DONE_MOST and line.endswith("and 40 more")


async def test_the_time_a_run_is_made_to_wait_has_a_limit(daemon, add, fan, steps, monkeypatch):
    """What it asked for goes on for as long as it's in a run."""
    monkeypatch.setattr(apart, "QUESTIONS_AT_ONCE", 10.0)
    monkeypatch.setattr(apart, "WAITED_MOST_IN_A_RUN", 0.5)
    device = await add("outputs.set(fan, 'on')", fan=fan.channels[0])
    await at(daemon, fan, "on")
    await limit(daemon, device, steps, 0.5)
    began = time.monotonic()
    steps.does("while True: outputs.set(fan, 'on')")
    await at(daemon, fan, "off", "its default state")
    assert time.monotonic() - began < 5


async def test_a_mistake_in_its_code_is_said_with_where_it_is(daemon, add, steps, caplog):
    device = await add()
    steps.does("1 / 0")
    await eventually(lambda: daemon.status_of(device.id).message == "ZeroDivisionError: division by zero")
    assert "told.py" in caplog.text and "in _does" in caplog.text
    with pytest.raises(ModuleFault, match="KeyError"):
        await do(daemon, device, "self.state['nothing']")


async def test_whatever_happens_to_it_nothing_stays_on_that_it_doesnt_ask_for(
    daemon, add, fan, steps, monkeypatch, tmp_path
):
    """Its process ends, it hangs and fails at random moments. In the end the fan is at what it says."""
    monkeypatch.setattr(apart, "AGAIN_AFTER", 0.02)
    monkeypatch.setattr(apart, "AGAIN_MOST", 0.1)
    monkeypatch.setattr("mycodo.daemon.runner.COMMAND_TIMEOUT", 0.3)
    monkeypatch.setattr(functions, "CARRY_ON_FOR", 0.5)
    seed = int(os.environ.get("MYCODO_TEST_SEED", random.randrange(10**6)))
    chance, wants = random.Random(seed), tmp_path / "wants"
    wants.write_text("off")
    # It says what it wants only when that's something else than the last time: it relies on what it remembers
    asks = (
        f"wants = Path({str(wants)!r}).read_text()\n"
        "if getattr(self, 'last', None) != wants: self.last = wants; outputs.set(fan, wants)\n"
    )
    device = await add(asks, period=0.1, fan=fan.channels[0])
    await limit(daemon, device, steps, 0.3)
    goes_wrong = [
        "os._exit(3)",
        "os.kill(os.getpid(), 9)",
        "time.sleep(60)",
        # What it asked for doesn't count then, or ends: it has to ask again
        "self.last = None; raise ValueError('broken')",
        "threading.Timer(0.02, os._exit, [3]).start()",
        "",
        "",
    ]
    for _ in range(12):
        before, after = chance.choice(goes_wrong), chance.choice(goes_wrong)
        steps.does(f"{before}\n{asks}{after}")
        beside = tmp_path / "beside"
        beside.write_text(chance.choice(["on", "off"]))
        beside.replace(wants)
        if chance.random() < 0.3:
            with contextlib.suppress(ModuleError, ModuleFault):
                await do(daemon, device, chance.choice(goes_wrong))
        await asyncio.sleep(chance.choice([0.05, 0.2, 0.5]))
    steps.does(asks)
    for last in chance.choice([("on", "off"), ("off", "on")]):
        beside.write_text(last)
        beside.replace(wants)
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(15):
                while state_of(daemon, fan).state != last or daemon.status_of(device.id).state != RUNNING:
                    await asyncio.sleep(0.02)
        said = json.dumps([wanted(daemon, fan), daemon.status_of(device.id).as_dict()], default=str)
        assert state_of(daemon, fan).state == last and daemon.status_of(device.id).state == RUNNING, (seed, said)
        # And it stays so
        await asyncio.sleep(0.8)
        assert state_of(daemon, fan).state == last, (seed, said)


# Does what it's told by a command: a user of the service's own can't read a test's files
REAL = """
import os, time
from mycodo.module import Function

MODULE = {
    "kind": "function", "id": "real", "name": "Real", "period": 0.1,
    "options": [{"id": "fan", "type": "channel", "label": "Fan", "controls": True}],
    "commands": [{"id": "do", "label": "Do", "fields": [{"id": "code", "type": "text", "label": "Code"}]}],
}

class Real(Function):
    def run(self):
        exec(self.state.get("does", ""))
        self.state["ran"] = self.state.get("ran", 0) + 1
    def do(self, code):
        found = {}
        exec(code, globals() | locals(), found)
        return found.get("said")
"""


@pytest.mark.skipif("MYCODO_TEST_MODULES_SOCKET" not in os.environ, reason="The service for modules isn't set up here")
async def test_with_the_service_as_systemd_runs_it(database, registry, store, tmp_path, write_module, valves):
    registry.add_file(write_module(REAL, "real.py"))
    path = Path(os.environ["MYCODO_TEST_MODULES_SOCKET"])
    daemon = Daemon(database, registry, store, stop_timeout=1, modules_socket=path, running_file=tmp_path / "running")
    await daemon.start()
    try:
        fan = add_output(daemon.devices, "Fan")
        await daemon.reload(fan.id)
        await running(daemon, fan)
        device = daemon.devices.add("function", "real", options={"fan": {"channel": fan.channels[0].id}})
        daemon.devices.update(device.id, period=0.1, enabled=True)
        await daemon.reload(device.id)
        await eventually(lambda: daemon.status_of(device.id).state == RUNNING)
        user, pid = (await do(daemon, device, "said = f'{os.getuid()} {os.getpid()}'")).split()
        assert FIRST_ID <= int(user) < FIRST_ID + 5000
        await do(daemon, device, "self.state['does'] = \"self.outputs.set(self.options.fan, 'on')\"")
        await at(daemon, fan, "on")
        # Its process ends: the next one has the same user, and goes on asking for it
        with pytest.raises(ModuleError):
            await do(daemon, device, "os._exit(3)")
        await eventually(lambda: daemon.status_of(device.id).state == RUNNING)
        after = (await do(daemon, device, "said = f'{os.getuid()} {os.getpid()}'")).split()
        assert after[0] == user and after[1] != pid and state_of(daemon, fan).state == "on"
        # One that hangs is ended, and what it asked for with it
        daemon._runners[device.id]._run_timeout = 0.5
        ran = int(await do(daemon, device, "said = self.state['ran']"))
        await eventually(lambda: daemon._runners[device.id]._context.state["ran"] > ran + 1)
        await do(daemon, device, "self.state['does'] = 'while True: pass'")
        await at(daemon, fan, "off", "its default state")
        assert daemon.status_of(device.id).state == ERROR
        daemon.devices.update(device.id, enabled=False)
        await daemon.reload(device.id)
        daemon.devices.delete(device.id)
        await daemon.reload(device.id)
    finally:
        await daemon.stop()


PLANNED = (
    TOLD.replace('"id": "told", "name": "Told"', '"id": "planned", "name": "Planned"')
    .replace(
        """        {"id": "folder",""",
        """        *tracking.options("target", of="level", wait_for_clock=False),
        {"id": "plan", "type": "method", "label": "Plan"},
        {"id": "folder",""",
    )
    .replace("import Function, ModuleError", "import Function, ModuleError, tracking")
)


async def test_it_follows_methods_and_its_place_is_kept_by_mycodo(daemon, registry, steps, write_module, database):
    registry.add_file(write_module(PLANNED, "planned.py"))
    registry.add_file(Path(run_program.__file__), "builtin")
    assert registry.problems == {}
    service = MethodService(database, registry)
    mash = service.add("program", "Mash", {"kind": "temperature"})
    service.set_rows(mash.id, [{"length": 3600, "value": 50}, {"length": 3600, "value": 70}])
    ahead = 0
    daemon.methods.now = lambda *_: datetime.now(UTC) + timedelta(seconds=ahead)
    probe = daemon.devices.add("input", "probe", name="Tent")
    steps.does("")
    picked = {"method": mash.id}
    run = daemon.devices.add("function", "run_program", options={"program": picked})
    daemon.devices.update(run.id, enabled=True)
    await daemon.reload(run.id)
    device = daemon.devices.add(
        "function",
        "planned",
        options={
            "folder": str(steps.folder),
            "plan": picked,
            "level": {"measurement": probe.measurements[0].id},
            "target_source": "program",
            "target_run": {"device": run.id},
        },
    )
    daemon.devices.update(device.id, enabled=True)
    await daemon.reload(probe.id)
    await daemon.reload(device.id)
    await eventually(lambda: daemon.status_of(device.id).state == RUNNING)
    says = "answer = self.method(self.options.plan); said = f'{answer.what} {answer.value} {answer.stands.number}'"
    assert await do(daemon, device, says) == "value 50.0 1"
    assert await do(daemon, device, "said = self.tracked('target').value") == "50.0"
    ahead = 4000
    assert await do(daemon, device, says) == "value 70.0 2"
    assert await do(daemon, device, "said = self.tracked('target').value") == "70.0"
    # The one that goes by the run is where that is, and the other at its own place
    await daemon.command(run.id, "start_over", {})
    assert await do(daemon, device, "said = self.method('target_program').value") == "50.0"
    says = says.replace("self.options.plan", "'plan'")
    assert await do(daemon, device, says) == "value 70.0 2"
    # It can go on with a program as a user would, and is told the steps that were passed by themselves
    says = says.replace("answer = self.method('plan')", "answer = self.program('plan').previous_step()")
    assert await do(daemon, device, says) == "value 50.0 1"
    assert await do(daemon, device, "said = len(self.program('plan').look().passed)") == "0"
    ahead += 4000
    passed = (
        "said = [(one.number, one.round, one.left.tzinfo is not None) for one in self.program('plan').look().passed]"
    )
    assert await do(daemon, device, passed) == "[(0, 0, True)]"
    assert await do(daemon, device, passed) == "[]"
    with pytest.raises(ModuleError, match="has no days"):
        await do(daemon, device, "self.program('plan').at_day(5)")
    says = says.replace("self.program('plan').previous_step()", "self.method('plan')")
    # The place is Mycodo's: it isn't among what the module kept, and can't be written by it
    assert await do(daemon, device, "said = dict(self.run_state)") == "{}"
    with pytest.raises(ModuleError, match="those are Mycodo's"):
        await do(daemon, device, "self.run_state['method:plan'] = {}; self.run_state.save()")
    with pytest.raises(ModuleError, match="no value 'plan' to track"):
        await do(daemon, device, "self.tracked('plan')")
    # A process that ends doesn't take it along
    await end(daemon, device)
    await eventually(lambda: daemon.status_of(device.id).state == RUNNING, timeout=20)
    await ran(steps)
    assert await do(daemon, device, says) == "value 70.0 2"


async def test_the_sun_of_any_place_from_a_process_of_its_own(daemon, add, steps):
    device = await add()
    says = "from datetime import date; day = self.sun(date(2026, 6, 21), 51.48, 0.0{}); said = f'{{{}}}'"
    assert await do(daemon, device, says.format("", "day.rise:%H:%M %Z} {day.up")) == "03:42 UTC False"
    assert await do(daemon, device, says.format(", zenith=108", "day.rise} {day.up")) == "None True"
    # Its day is a day of the calendar here
    zone = "from mycodo.zone import system_zone; said = system_zone().key"
    assert await do(daemon, device, zone) == system_zone().key
    for asked, wrong in (
        ("'tomorrow', 0, 0", "takes a day"),
        ("date(2026, 6, 21), None, 0", "takes a latitude"),
        ("date(2026, 6, 21), 91, 0", "latitude is between"),
        ("date(2026, 6, 21), 0, 0, 200", "zenith is between"),
    ):
        with pytest.raises(ModuleError, match=wrong):
            await do(daemon, device, f"from datetime import date; self.sun({asked})")


async def test_what_a_regulating_one_asks_from_a_process_of_its_own(daemon, add, fan, steps):
    channel = fan.channels[0]
    device = await add("outputs.set(fan, 'on')", fan=channel)
    await eventually(lambda: daemon._channel_state(channel.id) == "on")
    assert await do(daemon, device, "said = str(outputs.about(fan))") == str(About("on_off", asked=True))

    # It has the option it saved at once, and its next runs have it
    code = "self.save_options(setpoint=self.options.setpoint + 1); said = f'{self.options.setpoint:g}'"
    assert await do(daemon, device, code) == "21"
    assert daemon.devices.get(device.id).options["setpoint"] == 21
    await eventually(lambda: steps.calls("run")[-1].endswith(" 21"))
    with pytest.raises(ModuleError, match="isn't one that a module can change"):
        await do(daemon, device, "self.save_options(folder='/')")

    steps.does("self.stand_down('Paused' if self.on_time else 'Paused between')")
    await eventually(lambda: daemon._channel_state(channel.id) == "off")
    await daemon.switch(channel.id, state="on")
    await ran(steps)
    assert daemon._channel_state(channel.id) == "on"


SOAKS = PLANNED.replace('"id": "planned", "name": "Planned"', '"id": "soaks", "name": "Soaks"').replace(
    '"type": "method", "label": "Plan"}',
    '"type": "method", "label": "Plan", "kinds": ["program"], "keeps_place": True, "measured_by": "level"}',
)


async def test_it_tells_a_program_what_its_steps_wait_for(daemon, registry, steps, write_module, database):
    registry.add_file(write_module(SOAKS, "soaks.py"))
    assert registry.problems == {}
    service = MethodService(database, registry)
    mash = service.add("program", "Mash", {"kind": "temperature"})
    service.set_rows(mash.id, [{"length": 3600, "value": value, "counts": "near"} for value in (100, 50)])
    # It measures 212 °F, which is 100 °C
    probe = daemon.devices.add("input", "probe", name="Kettle")
    steps.does("")
    level = {"measurement": probe.measurements[0].id}
    options = {"folder": str(steps.folder), "plan": {"method": mash.id}, "level": level, "target": 20}
    device = daemon.devices.add("function", "soaks", options=options)
    for one in (probe, device):
        daemon.devices.update(one.id, enabled=True)
        await daemon.reload(one.id)
    await eventually(lambda: daemon.status_of(device.id).state == RUNNING)
    look = (
        "look = self.program('plan').look(self.options.level); stands = look.answer.stands; "
        "said = f'{look.measured} {look.goal:.1f} {stands.number} {stands.reached}'"
    )
    await eventually(lambda: daemon.latest([level["measurement"]]))
    # What it waits for is in the unit it reads the measurement in
    assert await do(daemon, device, look) == "True 100.0 1 True"
    assert await do(daemon, device, "said = self.latest(self.options.level)") == "100.0"
    # Without the measurement nothing is known of it
    assert await do(daemon, device, "said = self.program('plan').look().measured") == "False"
    assert await do(daemon, device, look.replace("look = ", "self.program('plan').next_step(); look = ")) == (
        "True 50.0 2 False"
    )
    assert await do(daemon, device, "said = self.program('plan').more_time(60).stands.number") == "2"
