# The fixtures of test_outputs.py are used by name
# ruff: noqa: F811
"""Functions run by the daemon: when they run, what becomes of what they ask for, and their commands."""

import asyncio
import dataclasses
import json
import threading
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from mycodo.daemon import functions
from mycodo.daemon.api import create_app
from mycodo.daemon.clock import EARLIEST, Clock
from mycodo.daemon.daemon import Daemon
from mycodo.db import DeviceState
from mycodo.measurements import Point
from mycodo.module import ModuleError
from mycodo.registry import InvalidOptions

from ..helpers import eventually
from .test_outputs import add, daemon, never_together, running, sets, state_of, valves  # noqa: F401
from .test_sharing import at, soon, wanted  # noqa: F401

pytestmark = pytest.mark.anyio

# A Function the tests steer through its class: what each run does, by the device's name
STEERED = """
from mycodo.module import Function

MODULE = {
    "kind": "function",
    "id": "ID",
    "name": "Steered",
    "period": 0.1,
    DECLARED
    "options": [
        {"id": "fan", "type": "channel", "label": "Fan", "controls": True},
        {"id": "valve", "type": "channel", "label": "Valve"},
        {"id": "level", "type": "measurement", "label": "Level"},
        {"id": "setpoint", "type": "number", "label": "Setpoint", "default": 20, "live": True},
        {"id": "size", "type": "number", "label": "Size", "default": 1},
        {"id": "wait", "type": "boolean", "label": "Wait until the clock is right", "default": True},
    ],
    "commands": [
        {"id": "raise_it", "label": "Raise", "fields": [
            {"id": "by", "type": "number", "label": "By", "required": True, "max": 10},
        ]},
        {"id": "fails", "label": "Fail"},
    ],
}


class Steered(Function):
    does = {}
    runs = []
    changes = []

    def run(self):
        Steered.runs.append((self.log.extra["device"], self.options.setpoint))
        does = Steered.does.get(self.log.extra["device"])
        if does is not None:
            does(self)

    CHANGED

    def raise_it(self, by):
        self.state["raised"] = self.state.get("raised", 0) + by
        self.show(f"Raised by {by:g}")
        return f"Raised by {by:g}"

    def fails(self):
        raise ValueError("broken")
"""
NOW = EARLIEST + 5_000_000
CHANGED = """def changed(self, change):
        Steered.changes.append(change)
"""


@pytest.fixture
def system(tmp_path):
    """A system the test plays: its clock chips, which start of it this is, and what the kernel says."""

    class System:
        chips, boot_id, file = tmp_path / "rtc", tmp_path / "boot_id", tmp_path / "clock"
        now, kernel = NOW, False

        def chip(self, says, name="rtc0"):
            (self.chips / name).mkdir(parents=True, exist_ok=True)
            (self.chips / name / "since_epoch").write_text(f"{says:.0f}\n")

        def clock(self):
            return Clock(self.file, self.chips, self.boot_id, lambda: self.kernel, lambda: self.now, linux=True)

    system = System()
    system.boot_id.write_text("one\n")
    return system


@pytest.fixture
def make(registry, write_module):
    """Load the steered Function, declared as a test needs it. Returns its class."""

    def load(module="steered", declared="", changed=""):
        text = STEERED.replace('"ID"', f'"{module}"').replace("DECLARED", declared).replace("CHANGED", changed)
        found = registry.add_file(write_module(text, f"{module}.py"), "builtin")
        assert registry.problems == {}
        return found.cls

    return load


@pytest.fixture
def steered(make):
    return make()


def function(devices, name="PID", module="steered", period=0.1, enabled=True, **options):
    device = devices.add("function", module, name=name, options=options)
    return devices.update(device.id, period=period, enabled=enabled)


def on(channel):
    return {"channel": channel.id}


async def ran(cls, times=1):
    """Wait for some more runs."""
    before = len(cls.runs)
    await eventually(lambda: len(cls.runs) >= before + times)


async def test_what_it_asks_for_lasts_until_its_deactivated(daemon, devices, valves, steered):
    fan = add(devices, "Fan")
    answers = []
    steered.does["PID"] = lambda self: answers.append(self.outputs.set(self.options.fan, "on"))
    pid = function(devices, fan=on(fan.channels[0]))
    await daemon.start()
    await at(daemon, fan, "on", "PID")
    await ran(steered, 5)
    assert daemon.status_of(pid.id).state == "running" and daemon.status_of(pid.id).last_run_at
    assert answers[-1].done and answers[-1].why == ""
    assert wanted(daemon, fan)["controllers"] == ["PID"]
    # Asked for in every run, switched once
    assert [call[1] for call in sets(valves, 0)] == ["off", "on"]
    devices.update(pid.id, enabled=False)
    assert await daemon.reload(pid.id) is None
    await at(daemon, fan, "off", "its default state")
    assert not wanted(daemon, fan)["controlled"]
    count = len(steered.runs)
    await asyncio.sleep(0.15)
    assert len(steered.runs) == count


async def test_one_that_controls_a_channel_and_doesnt_ask_has_it_off(daemon, devices, valves, steered):
    fan = add(devices, "Fan", settings={0: {"default": "on"}})
    function(devices, fan=on(fan.channels[0]))
    await daemon.start()
    await at(daemon, fan, "off", "PID")


async def test_what_still_runs_of_a_deactivated_one_switches_nothing(daemon, devices, valves, steered):
    fan = add(devices, "Fan")
    inside, go, said = threading.Event(), threading.Event(), []

    def slow(self):
        inside.set()
        go.wait(5)
        try:
            self.outputs.set(self.options.fan, "on")
        except ModuleError as error:
            said.append(str(error))
        self.run_state["step"] = 2
        said.append(dict(self.run_state))

    steered.does["PID"] = slow
    pid = function(devices, fan=on(fan.channels[0]))
    await daemon.start()
    await running(daemon, fan)
    await eventually(inside.is_set)
    devices.update(pid.id, enabled=False)
    stopping = asyncio.create_task(daemon.reload(pid.id))
    await eventually(lambda: not wanted(daemon, fan)["controlled"])
    go.set()
    await stopping
    assert len(said) == 2 and "can't switch anything any more" in said[0] and said[1] == {}
    assert state_of(daemon, fan).state == "off" and wanted(daemon, fan)["asking"] == []
    # Nor does the end of that run make it one that controls the channel again
    assert not wanted(daemon, fan)["controlled"]


async def test_a_run_that_fails_while_its_started_again_ends_nothing(daemon, devices, valves, steered):
    fan = add(devices, "Fan")
    inside, go = threading.Event(), threading.Event()
    waits = False

    def does(self):
        self.outputs.set(self.options.fan, "on")
        if waits and self.options.size == 1:
            inside.set()
            go.wait(5)
            raise ValueError("no")

    steered.does["PID"] = does
    pid = function(devices, fan=on(fan.channels[0]))
    await daemon.start()
    await at(daemon, fan, "on")
    # The run it's in would be the second in a row to fail
    daemon._runners[pid.id]._failures = 1
    waits = True
    await eventually(inside.is_set)
    daemon._runners[pid.id]._failures = 1
    calls = len(sets(valves, 0))
    devices.update(pid.id, options={"fan": on(fan.channels[0]), "size": 5})
    runner = daemon._runners[pid.id]
    again = asyncio.create_task(daemon.reload(pid.id))
    await eventually(lambda: runner._stopped)
    go.set()
    await again
    await ran(steered, 3)
    assert state_of(daemon, fan).state == "on" and "off" not in [call[1] for call in sets(valves, 0)[calls:]]


async def test_other_settings_dont_switch_it_off_and_on(daemon, devices, valves, steered):
    fan = add(devices, "Fan")
    steered.does["PID"] = lambda self: self.outputs.set(self.options.fan, "on")
    pid = function(devices, fan=on(fan.channels[0]))
    await daemon.start()
    await at(daemon, fan, "on")
    calls = len(sets(valves, 0))
    devices.update(pid.id, options={"fan": on(fan.channels[0]), "size": 5})
    await daemon.reload(pid.id)
    await ran(steered, 3)
    assert state_of(daemon, fan).state == "on" and "off" not in [call[1] for call in sets(valves, 0)[calls:]]
    # And what it doesn't ask for any more ends with its first run, also of a channel it doesn't use now
    steered.does["PID"] = lambda self: None
    devices.update(pid.id, options={"fan": on(fan.channels[1])})
    await daemon.reload(pid.id)
    await at(daemon, fan, "off")
    assert not wanted(daemon, fan)["controlled"] and wanted(daemon, fan, 1)["controllers"] == ["PID"]


async def test_a_live_option_and_a_name_are_taken_up_as_it_runs(daemon, devices, valves, steered):
    fan = add(devices, "Fan")
    steered.does["PID"] = lambda self: self.outputs.set(self.options.fan, "on")
    pid = function(devices, fan=on(fan.channels[0]), period=60)
    await daemon.start()
    await at(daemon, fan, "on")
    runner = daemon._runners[pid.id]
    devices.update(pid.id, options={"fan": on(fan.channels[0]), "setpoint": 24})
    await daemon.reload(pid.id)
    # At once, not a minute later
    await eventually(lambda: steered.runs[-1] == ("PID", 24))
    steered.does["Heating"] = steered.does["PID"]
    devices.update(pid.id, name="Heating")
    await daemon.reload(pid.id)
    await eventually(lambda: steered.runs[-1] == ("Heating", 24))
    await eventually(lambda: wanted(daemon, fan)["controllers"] == ["Heating"])
    assert daemon._runners[pid.id] is runner


async def test_one_failed_run_changes_nothing_and_the_second_ends_what_it_asked_for(daemon, devices, valves, steered):
    fan = add(devices, "Fan")
    fails = 0

    def does(self):
        nonlocal fails
        if fails:
            fails -= 1
            raise ValueError("no")
        self.outputs.set(self.options.fan, "on")

    steered.does["PID"] = does
    pid = function(devices, fan=on(fan.channels[0]))
    await daemon.start()
    await at(daemon, fan, "on")
    calls = len(sets(valves, 0))
    fails = 1
    await ran(steered, 4)
    assert daemon.status_of(pid.id).errors == 1 and daemon.status_of(pid.id).state == "running"
    assert len(sets(valves, 0)) == calls
    fails = 4
    await at(daemon, fan, "off", "its default state")
    assert daemon.status_of(pid.id).message == "ValueError: no"
    await at(daemon, fan, "on", "PID")
    assert wanted(daemon, fan)["controllers"] == ["PID"]


async def test_a_switch_by_hand_lasts_while_it_fails(daemon, devices, valves, steered):
    fan = add(devices, "Fan")

    def does(self):
        raise ModuleError("No measurement")

    steered.does["PID"] = does
    function(devices, fan=on(fan.channels[0]))
    await daemon.start()
    await running(daemon, fan)
    await eventually(lambda: len(steered.runs) >= 3 and not wanted(daemon, fan)["controlled"])
    await daemon.switch(fan.channels[0].id, "on", by="the user kyle")
    await ran(steered, 4)
    assert state_of(daemon, fan).state == "on" and state_of(daemon, fan).by == "the user kyle"


async def test_a_run_that_doesnt_return(daemon, devices, valves, steered, monkeypatch):
    monkeypatch.setattr(functions, "RUN_TIMEOUT", 0.1)
    fan = add(devices, "Fan")
    go, hangs, said = threading.Event(), False, []

    def does(self):
        self.outputs.set(self.options.fan, "on")
        if hangs:
            go.wait(5)
            try:
                self.outputs.set(self.options.fan, "on")
            except ModuleError as error:
                said.append(str(error))

    steered.does["PID"] = does
    pid = function(devices, fan=on(fan.channels[0]))
    await daemon.start()
    await at(daemon, fan, "on")
    hangs = True
    await at(daemon, fan, "off", "its default state")
    assert "didn't finish in 0.1 seconds" in daemon.status_of(pid.id).message
    with pytest.raises(ModuleError, match="is busy"):
        await daemon.command(pid.id, "raise_it", {"by": 1})
    hangs = False
    go.set()
    await at(daemon, fan, "on", "PID")
    assert said == [functions.LATE_TEXT]


async def test_what_it_keeps_off_stays_off_when_it_fails(daemon, devices, valves, steered):
    pump = add(devices, "Pump", settings={0: {"default": "on"}})
    fails = full = False

    def does(self):
        if fails:
            raise ValueError("no")
        if full:
            self.outputs.free(self.options.valve)
        else:
            self.outputs.keep_off(self.options.valve, "the tank is empty")

    steered.does["PID"] = does
    rule = function(devices, valve=on(pump.channels[0]))
    await daemon.start()
    await at(daemon, pump, "off", "PID, which keeps it off")
    fails = True
    await ran(steered, 4)
    assert wanted(daemon, pump)["kept_off_by"] == [{"function": rule.id, "name": "PID", "why": "the tank is empty"}]
    fails, full = False, True
    await at(daemon, pump, "on")
    full = False
    await at(daemon, pump, "off")
    # Started again with other settings, it's over once it says nothing of it, and not before
    steered.does["PID"] = lambda self: self.waiting("No level yet")
    devices.update(rule.id, options={"valve": on(pump.channels[0]), "size": 2})
    await daemon.reload(rule.id)
    await ran(steered, 3)
    assert state_of(daemon, pump).state == "off"
    steered.does["PID"] = None
    await at(daemon, pump, "on")


async def test_waiting_leaves_its_outputs_as_they_are(daemon, devices, valves, steered):
    fan = add(devices, "Fan")
    await daemon.start()
    await running(daemon, fan)
    await daemon.switch(fan.channels[0].id, "on", by="the user kyle")
    steered.does["PID"] = lambda self: self.waiting("No measurement yet")
    pid = function(devices, fan=on(fan.channels[0]))
    await daemon.reload(pid.id)
    await ran(steered, 3)
    assert state_of(daemon, fan).state == "on"
    assert daemon.status_of(pid.id).waiting == "No measurement yet"
    steered.does["PID"] = lambda self: self.show("21 °C, enough")
    await at(daemon, fan, "off", "PID")
    status = daemon.status_of(pid.id)
    assert (status.waiting, status.doing) == ("", "21 °C, enough")
    assert json.loads(json.dumps(status.as_dict()))["doing"] == "21 °C, enough"
    # And in parts, for a program: only what can be sent on, and no more than so much
    steered.does["PID"] = lambda self: self.show(
        "Held", mode="hold", left=5, on=None, no=float("nan"), more=[1], far=10**400
    )
    await eventually(lambda: daemon.status_of(pid.id).doing == "Held")
    assert daemon.status_of(pid.id).as_dict()["details"] == {"mode": "hold", "left": 5, "on": None}


async def test_what_it_did_is_a_line_with_why(daemon, devices, valves, steered):
    fan = add(devices, "Fan")
    warm = False

    def does(self):
        self.show("24 °C" if warm else "18 °C")
        self.outputs.set(self.options.fan, "off" if warm else "on")

    steered.does["PID"] = does
    pid = function(devices, fan=on(fan.channels[0]))
    await daemon.start()
    await at(daemon, fan, "on")
    await ran(steered, 3)
    warm = True
    await at(daemon, fan, "off")
    await ran(steered, 3)
    lines = [line["message"] for line in daemon.device_log.lines(pid.id)]
    assert [line for line in lines if "°C" in line] == ["PID: Fan: Inlet on (18 °C)", "PID: Fan: Inlet off (24 °C)"]


async def test_what_the_answer_says(daemon, devices, valves, steered, soon):
    fan = add(devices, "Fan")
    never_together(devices, fan.channels[0], fan.channels[1])
    answers = []
    steered.does["PID"] = lambda self: answers.append(self.outputs.set(self.options.fan, "on"))
    await daemon.start()
    await running(daemon, fan)
    channel, share = fan.channels[0].id, daemon.sharing

    async def says(state, why):
        await eventually(lambda: answers and answers[-1].state == state and why in answers[-1].why)

    await daemon.switch(fan.channels[1].id, "on", by="the user kyle")
    pid = function(devices, fan=on(fan.channels[0]))
    await daemon.reload(pid.id)
    await says("waiting", "never on together")
    await daemon.switch(fan.channels[1].id, "off", by="the user kyle")
    await says("done", "")
    share.keep_off(channel, "tank", "Tank empty", "2 cm")
    await says("waiting", "is kept off by Tank empty")
    share.leave("tank")
    await says("done", "")
    await daemon.override(channel, "off", by="kyle")
    await says("waiting", "is overridden by kyle")
    valves.fail = OSError("no answer")
    await daemon.give_back(channel)
    await says("failed", "OSError: no answer")
    valves.fail = None
    await says("done", "")


async def test_a_mistake_in_what_it_asks_is_its_error(daemon, devices, valves, steered):
    fan = add(devices, "Fan")
    wrong = [
        (("on", 30), "takes no amount"),
        (("up",), '"on" or "off"'),
        ((), '"on" or "off"'),
        (("on", None, -1), "more than 0 seconds"),
    ]
    said = []

    def does(self):
        for given, _ in wrong:
            try:
                self.outputs.set(self.options.fan, *given)
            except ModuleError as error:
                said.append(str(error))
        self.outputs.set(self.options.valve, "on")

    steered.does["PID"] = does
    pid = function(devices, fan=on(fan.channels[0]))
    await daemon.start()
    await eventually(lambda: daemon.status_of(pid.id).message == "No channel is chosen")
    assert all(why in text for (_, why), text in zip(wrong, said, strict=False)) and len(said) >= 4


async def test_it_runs_at_changes_of_what_it_uses(daemon, devices, valves, make, registry):
    steered = make("reacts", '"on_change": True,', CHANGED)
    fan, probe = add(devices, "Fan"), devices.add("input", "probe", name="Level")
    level = probe.measurements[0].id
    rule = devices.add(
        "function",
        "reacts",
        name="PID",
        options={"fan": on(fan.channels[0]), "valve": on(fan.channels[1]), "level": {"measurement": level}},
    )
    rule = devices.update(rule.id, period=None, enabled=True)
    steered.does["PID"] = lambda self: self.outputs.set(self.options.fan, "on")
    await daemon.start()
    await at(daemon, fan, "on")
    await asyncio.sleep(0.1)
    # Once at its start, and once for the valve, whose state wasn't known before. Not for its own fan.
    steered.changes.clear()
    count = len(steered.runs)
    await asyncio.sleep(0.1)
    assert len(steered.runs) == count
    # A press shorter than a run isn't missed
    await daemon.switch(fan.channels[1].id, "on", by="the user kyle")
    await daemon.switch(fan.channels[1].id, "off", by="the user kyle")
    daemon._publish_points(probe.id, [Point(level, datetime.now(UTC), 3.0), Point("other", datetime.now(UTC), 1.0)])
    await eventually(lambda: len(steered.changes) == 3)
    assert [(one.kind, one.value) for one in steered.changes] == [
        ("channel", "on"),
        ("channel", "off"),
        ("measurement", 3.0),
    ]
    options = daemon._runners[rule.id]._context.options
    assert steered.changes[0].of(options.valve) and not steered.changes[0].of(options.fan)
    assert steered.changes[2].of(options.level)
    await eventually(lambda: len(steered.runs) > count)


async def test_a_change_thats_in_a_run_that_fails_isnt_the_end_of_the_others(daemon, devices, make):
    steered = make(
        "reacts", '"on_change": True,', "def changed(self, change):\n        Steered.does['change'](change)\n"
    )
    seen = []

    def change(one):
        seen.append(one.value)
        if one.value == 2.0:
            raise ValueError("two")

    steered.does["change"] = change
    probe = devices.add("input", "probe", name="Level")
    level = probe.measurements[0].id
    function(devices, module="reacts", period=None, level={"measurement": level})
    await daemon.start()
    await eventually(lambda: steered.runs)
    daemon._publish_points(probe.id, [Point(level, datetime.now(UTC), float(value)) for value in range(5)])
    await eventually(lambda: seen == [0.0, 1.0, 2.0, 3.0, 4.0])


async def test_when_it_cant_keep_up_the_oldest_values_go_and_no_switch(daemon, devices, valves, make, monkeypatch):
    monkeypatch.setattr(functions, "CHANGES_MOST", 5)
    monkeypatch.setattr(functions, "SLOWED_TO", 0.05)
    steered = make("reacts", '"on_change": True,', CHANGED)
    fan, probe = add(devices, "Fan"), devices.add("input", "probe", name="Level")
    level, valve = probe.measurements[0].id, fan.channels[1].id
    inside, go = threading.Event(), threading.Event()

    def does(self):
        inside.set()
        go.wait(5)

    await daemon.start()
    await running(daemon, fan)
    steered.does["PID"] = does
    rule = function(devices, module="reacts", period=None, level={"measurement": level}, valve={"channel": valve})
    await daemon.reload(rule.id)
    await eventually(inside.is_set)
    await daemon.switch(valve, "on", by="the user kyle")
    daemon._publish_points(probe.id, [Point(level, datetime.now(UTC), float(value)) for value in range(10)])
    assert daemon._runners[rule.id]._left_out
    go.set()
    await eventually(lambda: len(steered.changes) == 5)
    assert [one.value for one in steered.changes] == ["on", 6.0, 7.0, 8.0, 9.0]
    # Said until it has caught up
    await eventually(lambda: daemon.status_of(rule.id).note == "")


async def test_two_that_set_each_other_off_are_slowed_down(daemon, devices, valves, make, monkeypatch):
    monkeypatch.setattr(functions, "SLOWED_TO", 0.2)
    monkeypatch.setattr(functions, "OFTEN_SECONDS", 1.0)
    steered = make("reacts", '"on_change": True,')
    fan = add(devices, "Fan")
    one, other = fan.channels[0], fan.channels[1]

    def opposite(mine, theirs, says):
        def does(self):
            if stop:
                return
            self.outputs.set(mine, says[self.outputs.state(theirs) == "on"])

        return does

    stop = False
    steered.does["A"] = opposite(one.id, other.id, {True: "off", False: "on"})
    steered.does["B"] = opposite(other.id, one.id, {True: "on", False: "off"})
    first = function(devices, "A", "reacts", None, valve=on(other))
    second = function(devices, "B", "reacts", None, valve=on(one))
    await daemon.start()
    await eventually(lambda: daemon.status_of(first.id).note == functions.SLOWED_TEXT)
    await eventually(lambda: daemon.status_of(second.id).note == functions.SLOWED_TEXT)
    before = len(steered.runs)
    await asyncio.sleep(0.5)
    # Each once in 0.2 s, not hundreds of times
    assert len(steered.runs) - before <= 8
    # Over by itself, though nothing changes any more
    stop = True
    await eventually(lambda: daemon.status_of(first.id).note == "" and daemon.status_of(second.id).note == "")


async def test_a_time_it_asks_to_be_run_at(daemon, devices, steered):
    then = datetime.now(UTC) + timedelta(seconds=0.4)
    asks = [0.05, then]
    said = []

    def does(self):
        when = asks.pop(0) if asks else None
        if when is not None:
            self.run_again(when)
        for wrong in (datetime(2026, 1, 1), -1, float("nan"), True):
            try:
                self.run_again(wrong)
            except ModuleError as error:
                said.append(str(error))

    steered.does["PID"] = does
    function(devices, period=60)
    await daemon.start()
    # On a busy machine the third run may have happened by the time this looks
    await eventually(lambda: len(steered.runs) >= 2)
    await eventually(lambda: len(steered.runs) == 3)
    assert datetime.now(UTC) >= then and len(said) == 12
    # It counts for the next run only
    await asyncio.sleep(0.2)
    assert len(steered.runs) == 3


async def test_what_it_was_in_the_middle_of(daemon, devices, database, registry, store, steered, tmp_path):
    def does(self):
        self.run_state["step"] = self.run_state.get("step", 0) + 1
        self.state["total"] = self.state.get("total", 0) + 1

    def saved(device):
        with database.read() as session:
            return {row.key: row.value for row in session.query(DeviceState).filter_by(device_id=device.id)}

    steered.does["PID"] = does
    pid = function(devices, period=60)
    await daemon.start()
    await eventually(lambda: saved(pid) == {"run:step": 1, "total": 1})
    # Kept with other settings, and when Mycodo is started again
    devices.update(pid.id, options={"size": 3})
    await daemon.reload(pid.id)
    await eventually(lambda: saved(pid) == {"run:step": 2, "total": 2})
    # Emptied when a user deactivates it
    devices.update(pid.id, enabled=False)
    assert saved(pid) == {"total": 2}
    await daemon.reload(pid.id)
    devices.update(pid.id, enabled=True)
    await daemon.reload(pid.id)
    await eventually(lambda: saved(pid) == {"run:step": 1, "total": 3})


async def test_commands(daemon, devices, steered):
    pid = function(devices, period=60)
    idle = function(devices, "Idle", enabled=False)
    await daemon.start()
    await eventually(lambda: steered.runs)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(create_app(daemon)), base_url="http://daemon") as client:

        async def ask(device, **asked):
            answer = await client.post(f"/devices/{device.id}/command", json=asked)
            return answer.status_code, answer.json()

        assert await ask(pid, command="raise_it", fields={"by": 2}, by="kyle") == (200, {"said": "Raised by 2"})
        status, said = await ask(pid, command="raise_it", fields={"by": 20})
        assert status == 400 and "by" in said["errors"]
        assert (await ask(pid, command="raise_it"))[1]["errors"] == {"by": "This is needed"}
        assert (await ask(pid, command="run"))[0] == 404
        assert (await ask(idle, command="raise_it", fields={"by": 2}))[0] == 404
        assert await ask(pid, command="fails") == (502, {"error": "ValueError: broken"})
    # Who asked is told, and the device isn't in error for it
    assert daemon.status_of(pid.id).state == "running" and daemon.status_of(pid.id).doing == "Raised by 2"
    assert any("Raise, by kyle" in line["message"] for line in daemon.device_log.lines(pid.id))


async def test_commands_of_other_devices(daemon, devices, registry, write_module):
    text = """
from mycodo.module import Input

MODULE = {
    "kind": "input", "id": "MODULE_ID", "name": "Counter", "listens": LISTENS, "period": 0.05,
    "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}],
    "commands": [{"id": "clear", "label": "Clear"}],
}


class Counter(Input):
    def measure(self):
        return {0: 1.0}

    def listen(self):
        while not self.stopping:
            self.sleep(0.01)

    def clear(self):
        return "Cleared"
"""
    for name, listens in (("counter", "False"), ("hearer", "True")):
        registry.add_file(
            write_module(text.replace("MODULE_ID", name).replace("LISTENS", listens), f"{name}.py"), "builtin"
        )
    assert registry.problems == {}
    counter, hearer = devices.add("input", "counter"), devices.add("input", "hearer")
    for one in (counter, hearer):
        devices.update(one.id, enabled=True)
    await daemon.start()
    await running(daemon, counter)
    await running(daemon, hearer)
    assert await daemon.command(counter.id, "clear", {}) == "Cleared"
    with pytest.raises(ModuleError, match="listens all the time"):
        await daemon.command(hearer.id, "clear", {})
    with pytest.raises(InvalidOptions):
        await daemon.command(counter.id, "clear", {"what": 1})


@pytest.mark.parametrize("source", ["custom", "builtin"])
async def test_a_function_with_code_of_a_users_isnt_run_in_the_daemon(daemon, devices, registry, write_module, source):
    text = STEERED.replace('"ID"', '"mine"').replace("DECLARED", "").replace("CHANGED", "")
    if source == "builtin":
        # One that comes with Mycodo, and runs what a user types in
        text += '\nMODULE["options"] = [*MODULE["options"], {"id": "code", "type": "code", "label": "Code"}]\n'
    cls = registry.add_file(write_module(text, "mine.py"), source).cls
    mine = function(devices, module="mine")
    await daemon.start()
    assert daemon.status_of(mine.id).state == "error" and "aren't Mycodo's own" in daemon.status_of(mine.id).message
    assert cls.runs == []


async def test_when_mycodo_stops_functions_dont_switch_any_more(daemon, devices, valves, steered):
    fan = add(devices, "Fan", settings={0: {"shutdown": "off"}})
    steered.does["PID"] = lambda self: self.outputs.set(self.options.fan, "on")
    function(devices, fan=on(fan.channels[0]))
    await daemon.start()
    await at(daemon, fan, "on")
    await daemon.stop()
    assert [call[1] for call in sets(valves, 0)] == ["off", "on", "off"]


async def test_the_daemon_starts_what_a_function_uses_first(daemon, devices, valves, steered, monkeypatch):
    function(devices)
    fan = add(devices, "Fan")
    order, start = [], Daemon._start

    async def noted(self, device, resume=None):
        order.append(device.name)
        await start(self, device, resume)

    monkeypatch.setattr(Daemon, "_start", noted)
    await daemon.start()
    assert order == ["Fan", "PID"]
    await running(daemon, fan)


async def test_what_changes_during_a_run_is_taken_up_after_it(daemon, devices, make):
    steered = make("reacts", '"on_change": True, "clock": "wait",')
    inside, go = threading.Event(), threading.Event()

    def does(self):
        inside.set()
        go.wait(5)

    steered.does["PID"] = does
    pid = function(devices, module="reacts", period=None)
    await daemon.start()
    await eventually(inside.is_set)
    devices.update(pid.id, options={"setpoint": 24})
    await daemon.reload(pid.id)
    go.set()
    await eventually(lambda: steered.runs == [("PID", 20), ("PID", 24)])
    # The same for a clock that's set meanwhile
    inside.clear()
    go.clear()
    daemon._runners[pid.id].clock_was_set()
    await eventually(inside.is_set)
    daemon._runners[pid.id].clock_was_set()
    go.set()
    await eventually(lambda: len(steered.runs) == 4)
    await asyncio.sleep(0.1)
    assert len(steered.runs) == 4


async def test_a_live_option_doesnt_move_its_times_and_a_new_period_does(daemon, devices, steered):
    pid = function(devices, period=60)
    await daemon.start()
    await eventually(lambda: daemon.status_of(pid.id).last_run_at)
    runner = daemon._runners[pid.id]
    due = runner._due
    devices.update(pid.id, options={"setpoint": 24})
    await daemon.reload(pid.id)
    await eventually(lambda: len(steered.runs) == 2 and runner._due == due)
    devices.update(pid.id, period=0.1)
    await daemon.reload(pid.id)
    await eventually(lambda: len(steered.runs) >= 6)
    assert daemon._runners[pid.id] is runner


async def test_live_options_that_arent_right_are_said(daemon, devices, steered):
    pid = function(devices, period=60)
    await daemon.start()
    await eventually(lambda: steered.runs)
    runner = daemon._runners[pid.id]
    wrong = dataclasses.replace(runner.device, options={**runner.device.options, "setpoint": "warm"})
    assert not runner.same_work(wrong)
    assert runner.same_work(dataclasses.replace(runner.device, options={**runner.device.options, "setpoint": 24}))


async def test_what_waits_has_a_limit(daemon, devices, valves, make, monkeypatch):
    monkeypatch.setattr(functions, "CHANGES_MOST", 5)
    monkeypatch.setattr(functions, "SWITCHES_MOST", 10)
    monkeypatch.setattr(functions, "OFTEN_SECONDS", 0.05)
    steered = make("reacts", '"on_change": True,', CHANGED)
    inside, go = threading.Event(), threading.Event()

    def does(self):
        inside.set()
        go.wait(5)

    steered.does["PID"] = does
    fan = add(devices, "Fan")
    await daemon.start()
    await running(daemon, fan)
    valve = fan.channels[1].id
    rule = function(devices, module="reacts", period=None, valve={"channel": valve})
    await daemon.reload(rule.id)
    await eventually(inside.is_set)
    # Its run doesn't return, maybe never
    runner = daemon._runners[rule.id]
    for number in range(20):
        runner.switched(valve, float(number))
    assert [one.value for one in runner._changes] == [float(number) for number in range(10, 20)]
    await asyncio.sleep(0.1)
    runner.switched(valve, 20.0)
    assert len(runner._arrived) == 1
    go.set()


async def test_only_the_last_of_what_changed_while_it_waited_for_the_clock(daemon, devices, valves, make, system):
    steered = make("reacts", '"on_change": True, "clock": "wait",', CHANGED)
    daemon.clock = system.clock()
    fan, probe = add(devices, "Fan"), devices.add("input", "probe", name="Level")
    level, valve = probe.measurements[0].id, fan.channels[1].id
    rule = function(devices, module="reacts", period=None, valve={"channel": valve}, level={"measurement": level})
    await daemon.start()
    await running(daemon, fan)
    await eventually(lambda: daemon.status_of(rule.id).waits_for_clock)
    for state in ("on", "off", "on", "off", "on"):
        await daemon.switch(valve, state, by="the user kyle")
    daemon._publish_points(probe.id, [Point(level, datetime.now(UTC), float(value)) for value in range(3)])
    await daemon.clock_is_right()
    await eventually(lambda: steered.runs)
    # Not five presses at once, hours later
    assert [one.value for one in steered.changes] == ["on", 2.0]
    await daemon.switch(valve, "off", by="the user kyle")
    await daemon.switch(valve, "on", by="the user kyle")
    await eventually(lambda: [one.value for one in steered.changes] == ["on", 2.0, "off", "on"])


async def test_one_that_asks_and_fails_every_time_doesnt_switch_over_and_over(daemon, devices, valves, steered):
    fan = add(devices, "Fan")
    answers, fails = [], True

    def does(self):
        answers.append(self.outputs.set(self.options.fan, "on"))
        if fails:
            raise ValueError("no")

    steered.does["PID"] = does
    pid = function(devices, fan=on(fan.channels[0]))
    await daemon.start()
    await running(daemon, fan)
    await eventually(lambda: len(steered.runs) >= 3)
    await at(daemon, fan, "off", "its default state")
    calls = len(sets(valves, 0))
    await ran(steered, 5)
    assert len(sets(valves, 0)) == calls
    assert answers[-1].state == "waiting" and "failed before" in answers[-1].why
    # Nor does it take the channel from a user
    await daemon.switch(fan.channels[0].id, "off", by="the user kyle")
    await ran(steered, 3)
    assert state_of(daemon, fan).by == "the user kyle" and not wanted(daemon, fan)["controlled"]
    # What the first run that works asked for counts, once it's over
    fails = False
    await at(daemon, fan, "on", "PID")
    await eventually(lambda: answers[-1].done)
    assert wanted(daemon, fan)["controllers"] == ["PID"] and daemon.status_of(pid.id).state == "running"


async def test_a_failing_one_goes_on_from_what_it_asked_itself(daemon, devices, valves, steered):
    """What it asks while it fails is only noted. Asked in steps, the last step counts, not the first."""
    fan = add(devices, "Fan")
    answers, fails = [], True

    def does(self):
        # Nothing of its own is there to go on from
        answers.append(self.outputs.set(self.options.fan, "on", going_on=True).state)
        answers.append(self.outputs.set(self.options.fan, "off").state)
        answers.append(self.outputs.set(self.options.fan, "on", going_on=True).state)
        if fails:
            raise ValueError("no")

    steered.does["PID"] = does
    function(devices, fan=on(fan.channels[0]))
    await daemon.start()
    await running(daemon, fan)
    # After one failed run what it asked for still counts, and from the second on it doesn't
    await eventually(lambda: len(answers) >= 12)
    assert answers[:12] == ["done"] * 6 + ["taken_over", "waiting", "waiting"] * 2
    fails = False
    await at(daemon, fan, "on", "PID")


async def test_what_a_failing_one_keeps_off_counts_at_once(daemon, devices, valves, steered):
    pump = add(devices, "Pump", settings={0: {"default": "on"}})
    empty = False

    def does(self):
        if empty:
            self.outputs.keep_off(self.options.valve, "the tank is empty")
        raise ValueError("no")

    steered.does["PID"] = does
    function(devices, valve=on(pump.channels[0]))
    await daemon.start()
    await at(daemon, pump, "on")
    await eventually(lambda: len(steered.runs) >= 4)
    empty = True
    await at(daemon, pump, "off", "PID, which keeps it off")


async def test_a_command_of_one_that_fails_still_switches(daemon, devices, valves, steered, monkeypatch):
    fan = add(devices, "Fan")

    def fails(self):
        raise ValueError("no")

    steered.does["PID"] = fails
    monkeypatch.setattr(
        steered, "raise_it", lambda self, by: self.outputs.set(self.options.valve, "on", duration=by).state
    )
    pid = function(devices, valve=on(fan.channels[0]))
    await daemon.start()
    await running(daemon, fan)
    await eventually(lambda: daemon._runners[pid.id]._failures >= 3)
    # Its period is long now, so no failed run ends it meanwhile
    daemon._runners[pid.id].device = dataclasses.replace(daemon._runners[pid.id].device, period=60)
    await ran(steered, 0)
    await asyncio.sleep(0.3)
    assert await daemon.command(pid.id, "raise_it", {"by": 5}) == "waiting"
    await at(daemon, fan, "on", "PID")


async def test_the_answer_to_an_off_that_isnt_done(daemon, devices, valves, steered):
    fan = add(devices, "Fan", settings={0: {"min_on": 0.6}})
    answers = []
    wants = "on"
    steered.does["PID"] = lambda self: answers.append(self.outputs.set(self.options.valve, wants))
    function(devices, valve=on(fan.channels[0]))
    await daemon.start()
    await at(daemon, fan, "on")
    wants = "off"
    # On for its shortest time first
    await eventually(lambda: answers and answers[-1].state == "waiting" and "shortest time on" in answers[-1].why)
    assert state_of(daemon, fan).state == "on"
    await eventually(lambda: answers[-1].done)
    assert state_of(daemon, fan).state == "off"
    # And one that isn't answered to: not only in the first run
    wants = "on"
    await at(daemon, fan, "on")
    await asyncio.sleep(0.7)
    valves.fail = OSError("no answer")
    wants = "off"
    await eventually(lambda: answers[-1].state == "failed")
    del answers[:]
    await eventually(lambda: len(answers) >= 4)
    assert {(one.state, one.why) for one in answers} == {("failed", "OSError: no answer")}
    valves.fail = None
    await eventually(lambda: answers[-1].done, timeout=20)
    assert state_of(daemon, fan).state == "off"


async def test_a_command_on_an_output_that_couldnt_start(daemon, devices, registry, write_module, monkeypatch):
    text = """
from mycodo.module import Output

MODULE = {
    "kind": "output", "id": "plug", "name": "Plug",
    "channels": [{"channel": 0, "type": "on_off", "name": "Plug"}],
    "commands": [{"id": "blink", "label": "Blink"}],
}


class Plug(Output):
    fails = True
    calls = []

    def set(self, channel, state=None, amount=None, duration=None):
        if Plug.fails:
            raise OSError("no answer")
        Plug.calls.append(state)

    def blink(self):
        Plug.calls.append("blink")
        return "Blinked"
"""
    plug = registry.add_file(write_module(text, "plug.py"), "builtin").cls
    assert registry.problems == {}
    lamp = devices.add("output", "plug", name="Lamp")
    devices.update(lamp.id, enabled=True)
    await daemon.start()
    await eventually(lambda: daemon.status_of(lamp.id).state == "error")
    with pytest.raises(ModuleError, match="isn't running"):
        await daemon.command(lamp.id, "blink", {})
    # So it doesn't look as if it had started either
    with pytest.raises(ModuleError, match="isn't running"):
        await daemon.switch(lamp.channels[0].id, "on", by="the user kyle")
    assert plug.calls == []


async def test_an_amount_is_given_once_or_refused(daemon, devices, registry, write_module, steered):
    text = """
from mycodo.module import Output

MODULE = {
    "kind": "output", "id": "doser", "name": "Doser",
    "channels": [{"channel": 0, "type": "amount", "name": "Acid"}],
}


class Doser(Output):
    given = []

    def set(self, channel, state=None, amount=None, duration=None):
        if amount == 13:
            raise ModuleError("Empty")
        Doser.given.append(amount)
"""
    text = text.replace("import Output", "import ModuleError, Output")
    doser = registry.add_file(write_module(text, "doser.py"), "builtin").cls
    assert registry.problems == {}
    acid = devices.add("output", "doser", name="Acid pump")
    devices.update(acid.id, enabled=True)
    answers = []

    def does(self):
        answers.append(self.outputs.set(self.options.valve, amount=2.5))
        answers.append(self.outputs.set(self.options.valve, amount=13))
        answers.append(self.outputs.set("nothing", amount=1))

    steered.does["PID"] = does
    await daemon.start()
    await running(daemon, acid)
    before = len(doser.given)
    pid = function(devices, period=60, valve=on(acid.channels[0]))
    await daemon.reload(pid.id)
    await eventually(lambda: len(answers) == 3)
    assert [one.state for one in answers] == ["done", "failed", "failed"] and answers[1].why == "Empty"
    assert doser.given[before:] == [2.5]
    # One that gives an amount and fails, every time: not over and over. It's given once a run worked.
    works = False

    def doses(self):
        answers.append(self.outputs.set(self.options.valve, amount=4))
        if not works:
            raise ValueError("no")

    steered.does["PID"] = doses
    devices.update(pid.id, period=0.1)
    await daemon.reload(pid.id)
    await eventually(lambda: answers[-1].state == "waiting")
    given = doser.given.count(4)
    await ran(steered, 4)
    assert doser.given.count(4) == given == 2
    works = True
    await eventually(lambda: answers[-1].done)
    before = len(doser.given)
    steered.does["PID"] = None
    await ran(steered, 2)
    before = len(doser.given)
    # An amount is given, not asked for: started again, it isn't given again by itself
    steered.does["PID"] = None
    devices.update(pid.id, options={**devices.get(pid.id).options, "size": 2})
    await daemon.reload(pid.id)
    await ran(steered, 0)
    assert doser.given[before:] == []
