# The fixtures of other files are used by name
# ruff: noqa: F811
"""Actions that aren't Mycodo's own: each in a process of its own, beside its Function's."""

import asyncio
import logging
import os
import signal
import sys
from types import SimpleNamespace

import pytest

from mycodo.daemon import actions, apart, functions
from mycodo.daemon.daemon import Daemon
from mycodo.daemon.runner import RUNNING
from mycodo.module import ModuleError
from mycodo.services.notifications import NotificationService

from ..helpers import eventually
from .test_apart import is_there, service  # noqa: F401
from .test_apart_functions import TOLD, do
from .test_apart_outputs import Hardware
from .test_outputs import add as add_output
from .test_outputs import running, state_of, valves  # noqa: F401
from .test_sharing import at, wanted

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(sys.platform == "win32", reason="A process copies itself on Linux only"),
]

# The Function of the other tests, with Actions
RUNS = TOLD.replace('"on_change": True,', '"on_change": True, "actions": True,')
# Writes each run to a file, and does what another file says
DONE = """
import os, time
from pathlib import Path
from mycodo.module import Action, ModuleError

MODULE = {
    "kind": "action", "id": "done", "name": "Done", "applies_to": ["function", "input"], "time_limit": 1,
    "options": [
        {"id": "folder", "type": "text", "label": "Folder"},
        {"id": "valve", "type": "channel", "label": "Valve"},
        {"id": "other", "type": "device", "label": "Device"},
    ],
}

class Done(Action):
    def run(self, values):
        folder = Path(self.options.folder)
        with open(folder / "calls", "a") as calls:
            calls.write(f"run {os.getpid()} {values.get('value')} {self.stopping}\\n")
        valve, other, outputs, devices, found = self.options.valve, self.options.other, self.outputs, self.devices, {}
        exec((folder / "does").read_text(), globals() | locals(), found)
        return found.get("said")
"""


@pytest.fixture
async def daemon(database, registry, store, tmp_path, service, write_module, valves):
    registry.add_file(write_module(RUNS, "told.py"))
    registry.add_file(write_module(DONE, "done.py"))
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
def told(caplog):
    caplog.set_level(logging.INFO, logger="mycodo.device")
    return lambda: "\n".join(record.getMessage() for record in caplog.records if record.name.startswith("mycodo."))


@pytest.fixture
async def tank(daemon):
    tank = add_output(daemon.devices, "Tank")
    await daemon.reload(tank.id)
    await running(daemon, tank)
    return tank


@pytest.fixture
async def function(daemon, tmp_path):
    """A user's Function with Actions, which does nothing by itself."""
    steps = Hardware(tmp_path / "function")
    device = daemon.devices.add("function", "told", name="Told", options={"folder": str(steps.folder)})
    daemon.devices.update(device.id, period=0.1, enabled=True)
    await daemon.reload(device.id)
    await eventually(lambda: daemon.status_of(device.id).state == RUNNING)
    return SimpleNamespace(id=device.id, steps=steps)


@pytest.fixture
def action(daemon, function, tmp_path):
    async def add(name, does="", no_wait=False, **options):
        steps = Hardware(tmp_path / name)
        steps.does(does)
        chosen = {"valve": {"channel": options["valve"].id}} if "valve" in options else {}
        chosen |= {"other": {"device": options["other"].id}} if "other" in options else {}
        device = daemon.devices.add(
            "action", "done", name=name, parent_id=function.id, options={"folder": str(steps.folder)} | chosen
        )
        daemon.devices.update(device.id, enabled=True, no_wait=no_wait)
        await daemon.reload(device.id)
        return SimpleNamespace(id=device.id, steps=steps)

    return add


def process_of(one):
    """The process of an Action's last run."""
    return int(one.steps.calls("run")[-1].split()[1])


async def test_a_users_action_runs_in_a_process_of_its_own(daemon, function, action, tank, told):
    opens = await action(
        "Open", 'said = f\'{outputs.set(valve, "on").state} for {values["name"]}\'', valve=tank.channels[0]
    )
    tells = await action("Tell", 'said = f\'{values["value"]:g} at {values["time"]:%Y}, {os.getpid()}\'')
    # Nothing is started for it before its first run
    assert daemon.status_of(opens.id).state == RUNNING and opens.steps.calls("run") == []
    # Its Function's run starts them, from its own process
    assert await do(daemon, function, "said = (self.run_actions(value=21.5), self.clock_right)") == "(True, True)"
    await eventually(lambda: "Told: Tell: 21.5 at " in told())
    assert "Told: Open: done for Told" in told()
    mine, its_functions = os.getpid(), int(await do(daemon, function, "said = os.getpid()"))
    assert len({mine, its_functions, process_of(opens), process_of(tells)}) == 4
    assert is_there(process_of(opens)) and opens.steps.calls("run")[-1].endswith("21.5 False")
    # What it asked for is its Function's request
    await at(daemon, tank, "on", "Told")
    assert wanted(daemon, tank)["by"] == ["Told"]
    assert daemon.status_of(opens.id).doing == "done for Told"
    # The next run is in the same process
    before = process_of(opens)
    assert await daemon.run_action(opens.id) == "done for Told"
    # Several lists, one after the other
    await do(daemon, function, "self.run_actions_in_order(('', {'value': 1}), ('', {'value': 2}))")
    await eventually(lambda: "Told: Tell: 2 at " in told())
    assert told().index("Told: Tell: 1 at ") < told().index("Told: Tell: 2 at ")
    assert process_of(opens) == before
    # Deactivated, its process ends, and its Function's doesn't
    daemon.devices.update(opens.id, enabled=False)
    await daemon.reload(opens.id)
    await eventually(lambda: not is_there(before))
    assert is_there(its_functions) and is_there(process_of(tells))
    daemon.devices.update(function.id, enabled=False)
    await daemon.reload(function.id)
    await eventually(lambda: not is_there(process_of(tells)) and not is_there(its_functions))
    await at(daemon, tank, "off")


async def test_all_a_users_action_can_ask_for(daemon, function, action, tank, told):
    idle = daemon.devices.add("function", "told", name="Idle", options={"folder": str(function.steps.folder)})
    asks = await action("Asks", valve=tank.channels[2], other=idle)
    for does, says in (
        ("said = outputs.set(valve, amount=30).state", "done"),
        ("said = outputs.set(valve, amount=40, going_on=True).state", "done"),
        ("said = outputs.state(valve)", "40.0"),
        ("devices.activate(other)", "done"),
        ("said = devices.command(other, 'do', code='said = self.options.setpoint')", "20.0"),
        ("devices.activate(other, False)", "done"),
        ("said = self.fill('{name}: {value}', values)", "Told: {value}"),
    ):
        asks.steps.does(does)
        assert await daemon.run_action(asks.id) == says, does
        if "activate(other)" in does:
            assert daemon.status_of(idle.id) is not None
    assert daemon.status_of(idle.id) is None
    for does, says in (
        ("outputs.keep_off(valve, 'no')", "An Action doesn't keep a channel off"),
        (f"devices.activate({function.id!r})", "only the devices chosen in its own options"),
        (f"devices.command({tank.id!r}, 'do')", "only the devices chosen in its own options"),
        ("devices.command(other, 'do')", "The device isn't running"),
    ):
        asks.steps.does(does)
        with pytest.raises(ModuleError, match=says):
            await daemon.run_action(asks.id)


async def test_one_that_takes_longer_than_its_time_has_its_process_ended(daemon, function, action, tank, told):
    hangs = await action("Hangs", "time.sleep(30)\noutputs.set(valve, 'on')", valve=tank.channels[0])
    await action("Next", "said = 'went on'")
    assert await daemon.run_actions(function.id)
    await eventually(lambda: "Told: Next: went on" in told())
    assert "Told: Hangs: failed: run() didn't finish in 1 seconds, so its process was ended" in told()
    before = process_of(hangs)
    await eventually(lambda: not is_there(before))
    assert state_of(daemon, tank).state == "off" and daemon.status_of(hangs.id).state == "error"
    # Its next run is in a new process
    hangs.steps.does("said = outputs.set(valve, 'on', duration=30).state")
    assert await daemon.run_action(hangs.id) == "done"
    assert process_of(hangs) != before and daemon.status_of(hangs.id).state == RUNNING
    await at(daemon, tank, "on", "Told")


async def test_one_that_fails_or_whose_process_ends_doesnt_stop_the_next(daemon, function, action, tank, told):
    fails = await action("Fails", "raise ModuleError('The pump did not answer')")
    ends = await action("Ends", "os._exit(3)")
    await action("Next", "said = 'went on'")
    assert await daemon.run_actions(function.id)
    await eventually(lambda: "Told: Next: went on" in told())
    assert "Told: Fails: failed: The pump did not answer" in told() and "Told: Ends: failed: " in told()
    assert daemon.status_of(fails.id).state == "error" and daemon.status_of(ends.id).state == "error"
    assert daemon.status_of(function.id).state == RUNNING
    ends.steps.does("said = 'back'")
    assert await daemon.run_action(ends.id) == "back"


async def test_a_run_thats_started_over_is_told_and_the_next_run_goes_on(daemon, function, action, tank, told):
    daemon.devices.update(function.id, actions_again="start_over")
    await daemon.reload(function.id)
    await eventually(lambda: daemon.status_of(function.id).state == RUNNING)
    waits = (
        "began = time.monotonic()\n"
        "while not self.stopping and time.monotonic() - began < 0.9: self.sleep(0.05)\n"
        "said = 'stopped' if self.stopping else 'through'"
    )
    long = await action("Long", waits)
    assert await daemon.run_actions(function.id)
    await eventually(lambda: len(long.steps.calls("run")) == 1)
    first = process_of(long)
    assert await daemon.run_actions(function.id)
    await eventually(lambda: "Told: Long: through" in told())
    # Told to stop, it returned, and ran again in the same process: stopping is of one run
    assert "Told: Its Actions are started over" in told() and is_there(first)
    calls = long.steps.calls("run")
    assert len(calls) == 2 and process_of(long) == first and calls[1].endswith("False")


async def test_what_a_users_action_asked_for_outlives_its_functions_process(
    daemon, function, action, tank, told, monkeypatch
):
    monkeypatch.setattr(functions, "CARRY_ON_FOR", 0.4)
    fan = tank.channels[1]
    opens = await action("Open", "said = outputs.set(valve, 'on').state", valve=tank.channels[0])
    assert await daemon.run_action(opens.id) == "done"
    assert await do(daemon, function, f"said = outputs.set({fan.id!r}, 'on').state") == "done"
    await at(daemon, tank, "on", "Told")
    await at(daemon, tank, "on", "Told", number=1)
    # The Function's process ends, as a crash does. What it asked for itself lasts a moment, and ends when
    # its next process doesn't ask again. What its Action asked for is still the Function's request.
    pid = int(await do(daemon, function, "said = os.getpid()"))
    os.kill(pid, signal.SIGKILL)
    await at(daemon, tank, "off", number=1)
    await asyncio.sleep(0.5)
    assert state_of(daemon, tank).state == "on" and wanted(daemon, tank)["by"] == ["Told"]
    assert is_there(process_of(opens))
    # Its Action can still end it
    opens.steps.does("said = outputs.off(valve).state")
    assert await daemon.run_action(opens.id) == "done"
    await at(daemon, tank, "off")


async def test_stopping_mycodo_ends_every_process(daemon, function, action, tank, told):
    long = await action("Long", "while not self.stopping: self.sleep(0.05)\nsaid = 'stopped'")
    stuck = await action("Stuck", "time.sleep(30)", no_wait=True)
    daemon.devices.update(long.id, position=5)
    await daemon.reload(long.id)
    assert await daemon.run_actions(function.id)
    await eventually(lambda: long.steps.calls("run") and stuck.steps.calls("run"))
    processes = [process_of(long), process_of(stuck), int(await do(daemon, function, "said = os.getpid()"))]
    began = asyncio.get_running_loop().time()
    await daemon.stop()
    assert asyncio.get_running_loop().time() - began < 5
    await eventually(lambda: not any(is_there(one) for one in processes))
    assert actions.LATE_TEXT not in told()


async def test_a_users_action_of_an_input_gets_what_was_measured(daemon, tank, tmp_path, told):
    probe = daemon.devices.add("input", "probe", name="Probe")
    steps = Hardware(tmp_path / "tell")
    steps.does(
        "said = f\"{sorted(values['values'].items())} {values['unit']} {values['time'].tzinfo} \""
        "\nsaid += outputs.set(valve, 'on', duration=30).state"
    )
    options = {"folder": str(steps.folder), "valve": {"channel": tank.channels[0].id}}
    tells = daemon.devices.add("action", "done", name="Tell", parent_id=probe.id, options=options)
    daemon.devices.update(tells.id, enabled=True)
    daemon.devices.update(probe.id, enabled=True)
    await daemon.reload(probe.id)
    await eventually(lambda: "Probe: Tell: [(0, 100.0), (1, 55.0)] °C UTC done" in told())
    # It switches as a user's module of an Input does: one switch, under its own name
    await at(daemon, tank, "on", "the action Tell of Probe")


@pytest.mark.parametrize("held_at", ["its start", "its loading"])
async def test_one_changed_while_its_process_starts_isnt_run(daemon, function, action, told, monkeypatch, held_at):
    slow = await action("Slow", "said = 'ran'")
    start, end, load = daemon._modules.start, daemon._modules.end, apart.Apart._load
    held, go, started, ended = asyncio.Event(), asyncio.Event(), [], []

    async def end_noted(process):
        await end(process)
        ended.append(process)

    async def start_slowly(key=None, *given, **named):
        if key == slow.id and held_at == "its start" and not go.is_set():
            # As while its libraries are installed
            held.set()
            await go.wait()
        process = await start(key, *given, **named)
        if key == slow.id:
            started.append(process)
        return process

    async def load_slowly(self, guest, text):
        if self._context.device.id == slow.id and held_at == "its loading" and not go.is_set():
            held.set()
            await go.wait()
        await load(self, guest, text)

    daemon._modules.start, daemon._modules.end = start_slowly, end_noted
    monkeypatch.setattr(apart.Apart, "_load", load_slowly)
    first = asyncio.create_task(daemon.run_action(slow.id))
    await held.wait()
    daemon.devices.update(slow.id, name="Slower")
    await daemon.reload(slow.id)
    go.set()
    (said,) = await asyncio.gather(first, return_exceptions=True)
    await asyncio.sleep(0.5)
    # The run that was asked of the one before isn't done by it after all, in a process nothing ends
    assert slow.steps.calls("run") == []
    assert isinstance(said, ModuleError) and "was stopped" in str(said)
    before = len(started)
    assert before == (0 if held_at == "its start" else 1) and ended == started
    assert await daemon.run_action(slow.id) == "ran"
    assert len(slow.steps.calls("run")) == 1 and len(started) == before + 1
    daemon.devices.update(slow.id, enabled=False)
    await daemon.reload(slow.id)
    await eventually(lambda: not is_there(process_of(slow)) and ended == started)


async def test_a_users_action_sends_a_message(daemon, function, action, told):
    does = "said = self.send_message(f'{values[\"name\"]} says so', 'Told')"
    tells = await action("Tell", does)
    sent = []
    daemon.notifier._send = lambda way, settings, mail: sent.append((way, mail.title, mail.text))
    NotificationService(daemon.database).save({"ntfy": True, "ntfy_topic": "abc"})
    await daemon.notifier.settings_changed()
    await daemon.run_action(tells.id, by="kyle")
    await eventually(lambda: len(sent) == 1)
    assert sent[0][:2] == ("ntfy", "Told") and sent[0][2].endswith(" says so")
    # Whom it goes to is the user's choice, not a module's
    tells.steps.does("said = self.send_message('x', to=['someone@example.org'])")
    with pytest.raises(ModuleError, match="Only Mycodo's own modules choose who a message goes to"):
        await daemon.run_action(tells.id, by="kyle")
