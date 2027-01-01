# The fixtures of other files are used by name
# ruff: noqa: F811
"""Actions run by the daemon: in their order, beside the Function or Input they belong to."""

import asyncio
import logging
import threading
from datetime import UTC, datetime

import httpx
import pytest

from mycodo.daemon import actions, context
from mycodo.daemon import daemon as daemon_module
from mycodo.daemon.api import create_app
from mycodo.db import Device
from mycodo.module import ModuleError
from mycodo.registry import InvalidOptions

from ..helpers import eventually
from .test_functions import CHANGED, STEERED, function, make, on, ran, steered  # noqa: F401
from .test_outputs import add, daemon, running, sets, state_of, valves  # noqa: F401
from .test_sharing import at, wanted

pytestmark = pytest.mark.anyio

# An Action the tests steer through its class: what each run does, by the device's name
ACT = """
from mycodo.module import Action

MODULE = {
    "kind": "action",
    "id": "ID",
    "name": "Act",
    "applies_to": ["function", "input"],
    DECLARED
    "options": [
        {"id": "valve", "type": "channel", "label": "Valve"},
        {"id": "other", "type": "device", "label": "Device"},
        {"id": "seconds", "type": "duration", "label": "Time", "default": 0},
    ],
}


class Act(Action):
    does = {}
    ran = []
    setups = []
    teardowns = []

    def setup(self):
        name = self.log.extra["device"]
        Act.setups.append(name)
        does = Act.does.get("setup " + name)
        if does is not None:
            does(self)

    def run(self, values):
        name = self.log.extra["device"]
        Act.ran.append((name, dict(values)))
        does = Act.does.get(name)
        return does(self, values) if does is not None else None

    def teardown(self):
        Act.teardowns.append(self.log.extra["device"])
"""


@pytest.fixture
def load(registry, write_module):
    """Load the steered Action, declared as a test needs it. Returns its class."""

    def load(module="act", declared=""):
        text = ACT.replace('"ID"', f'"{module}"').replace("DECLARED", declared)
        found = registry.add_file(write_module(text, f"{module}.py"), "builtin")
        assert registry.problems == {}
        return found.cls

    return load


@pytest.fixture
def act(load):
    return load()


@pytest.fixture
def acts(make):
    """The steered Function, with Actions."""
    return make(declared='"actions": True,')


@pytest.fixture
def told(caplog):
    """What the devices' logs say."""
    caplog.set_level(logging.INFO, logger="mycodo.device")
    return lambda: "\n".join(record.getMessage() for record in caplog.records if record.name.startswith("mycodo."))


def action(devices, parent, name, module="act", enabled=True, no_wait=False, action_list="", **options):
    device = devices.add("action", module, name=name, parent_id=parent.id, options=options, action_list=action_list)
    return devices.update(device.id, enabled=enabled, no_wait=no_wait)


def names(act):
    return [name for name, _ in act.ran]


def once(call):
    """Something a module does in one of its runs only."""
    done = []

    def does(self):
        if not done:
            done.append(True)
            call(self)

    return does


def held():
    """What a run does to wait until the test lets it go, or its run is over. Returns it with the event
    that lets it go, and the list of what each wait ended with."""
    go, ended = threading.Event(), []

    def does(self, values):
        while not go.is_set() and not self.stopping:
            self.sleep(0.01)
        ended.append("stopped" if self.stopping else "let go")
        return ended[-1]

    return does, go, ended


async def test_a_functions_actions_run_in_their_order_with_what_it_passes(daemon, devices, valves, acts, act, told):
    pid = function(devices)
    first, second = action(devices, pid, "First"), action(devices, pid, "Second")
    idle = action(devices, pid, "Idle", enabled=False)
    started = []
    act.does["First"] = lambda self, values: f"saw {values['value']:g}"
    acts.does["PID"] = once(lambda self: started.append(self.run_actions(value=21.5, message="Too warm")))
    await daemon.start()
    await eventually(lambda: names(act) == ["First", "Second"])
    assert started == [True]
    values = act.ran[0][1]
    assert (values["name"], values["value"], values["message"]) == ("PID", 21.5, "Too warm")
    assert isinstance(values["time"], datetime) and values["time"].utcoffset() is not None
    # Each is set up at its first run, and one that isn't active not at all
    assert act.setups == ["First", "Second"]
    # What each did is a line of its Function's log
    await eventually(lambda: "First: saw 21.5" in told() and "Second: done" in told())
    status = daemon.status_of(first.id)
    assert (status.state, status.doing) == ("running", "saw 21.5") and status.last_run_at is not None
    assert daemon.status_of(second.id).state == "running" and daemon.status_of(idle.id) is None

    assert await daemon.run_actions(pid.id, by="a user") is True
    await eventually(lambda: len(act.ran) == 4)
    assert act.setups == ["First", "Second"] and act.ran[2][1]["message"] == "Run now"
    assert "Its Actions are run, by a user" in told()
    await daemon.stop()
    assert sorted(act.teardowns) == ["First", "Second"]


async def test_one_that_fails_doesnt_stop_the_next(daemon, devices, valves, acts, act, told):
    pid = function(devices)
    broken, unready = action(devices, pid, "Broken"), action(devices, pid, "Unready")
    last = action(devices, pid, "Last")

    def fails(self, values):
        raise ModuleError("The pump didn't answer")

    def cant(self):
        raise ValueError("no such port")

    act.does["Broken"], act.does["setup Unready"] = fails, cant
    await daemon.start()
    await running(daemon, pid)
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: "Last: done" in told())
    assert names(act) == ["Broken", "Last"]
    assert "Broken: failed: The pump didn't answer" in told() and "Unready: failed: ValueError: no such port" in told()
    status = daemon.status_of(broken.id)
    assert (status.state, status.message, status.errors) == ("error", "The pump didn't answer", 1)
    assert daemon.status_of(unready.id).state == "error" and daemon.status_of(last.id).state == "running"
    # Its Function isn't in error for it
    assert daemon.status_of(pid.id).state == "running"

    # Its next run can work, and its setup() is tried again
    del act.does["Broken"], act.does["setup Unready"]
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: names(act)[2:] == ["Broken", "Unready", "Last"])
    assert act.setups.count("Unready") == 2
    await eventually(lambda: daemon.status_of(unready.id).state == "running")
    assert daemon.status_of(broken.id).state == "running"


async def test_one_that_takes_longer_than_its_time_is_left_behind(daemon, devices, valves, acts, load, told):
    act = load(declared='"time_limit": 0.2,')
    tank = add(devices)
    pid = function(devices)
    slow = action(devices, pid, "Slow", valve=on(tank.channels[0]))
    action(devices, pid, "Next")
    go, answers = threading.Event(), []

    def hangs(self, values):
        go.wait(10)
        try:
            answers.append(self.outputs.set(self.options.valve, "on"))
        except ModuleError as error:
            answers.append(str(error))

    act.does["Slow"] = hangs
    await daemon.start()
    await running(daemon, pid)
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: "Next: done" in told())
    assert "Slow: failed: run() didn't finish in 0.2 seconds" in told()
    assert daemon.status_of(slow.id).state == "error"
    # While it's still at it, it isn't run again, and the others are
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: told().count("Next: done") == 2)
    assert "Slow: left out: it's still busy with its last run" in told() and names(act).count("Slow") == 1
    # What it does once its time is over switches nothing
    go.set()
    await eventually(lambda: answers)
    assert answers == [actions.LATE_TEXT] and state_of(daemon, tank).state == "off"
    # Its next run is a new one
    act.does["Slow"] = lambda self, values: self.outputs.set(self.options.valve, "on", duration=30).state
    await eventually(lambda: not daemon._runners[slow.id].busy)
    assert await daemon.run_actions(pid.id)
    await at(daemon, tank, "on")
    await eventually(lambda: daemon.status_of(slow.id).state == "running")


async def test_a_list_that_still_runs_isnt_started_again(daemon, devices, valves, acts, act, told):
    pid = function(devices)
    action(devices, pid, "Long")
    action(devices, pid, "After")
    act.does["Long"], go, ended = held()
    await daemon.start()
    await running(daemon, pid)
    assert await daemon.run_actions(pid.id) is True
    await eventually(lambda: names(act) == ["Long"])
    assert await daemon.run_actions(pid.id) is False
    assert await daemon.run_actions(pid.id) is False
    go.set()
    await eventually(lambda: names(act) == ["Long", "After"])
    # Said once for a run, not each time
    assert told().count("Its Actions still run: they're not started again until they're done") == 1
    assert ended == ["let go"]
    await eventually(lambda: not daemon._lists[pid.id].running())
    assert await daemon.run_actions(pid.id) is True


async def test_or_its_started_over_when_thats_chosen(daemon, devices, valves, acts, act, told):
    pid = function(devices)
    devices.update(pid.id, actions_again="start_over")
    action(devices, pid, "Long")
    action(devices, pid, "Beside", no_wait=True)
    action(devices, pid, "After")
    act.does["Long"], go, ended = held()
    act.does["Beside"], _, beside = held()
    await daemon.start()
    await running(daemon, pid)
    assert await daemon.run_actions(pid.id) is True
    # One that isn't waited for doesn't hold up the next
    await eventually(lambda: names(act) == ["Long"])
    assert await daemon.run_actions(pid.id) is True
    # Each Action that was at it is told that its run is over, and then they run from the first
    await eventually(lambda: names(act) == ["Long", "Long"])
    assert ended == ["stopped"] and "Its Actions are started over" in told()
    go.set()
    await eventually(lambda: len(act.ran) == 4)
    assert sorted(names(act)[2:]) == ["After", "Beside"]
    assert ended == ["stopped", "let go"] and beside == []
    # Stopping ends the one that still runs, without waiting for its time
    await daemon.stop()
    assert beside == ["stopped"] and "didn't return" not in told()


async def test_one_that_isnt_waited_for_runs_beside_the_rest_and_ends_with_a_start_over(
    daemon, devices, valves, acts, act, told
):
    pid = function(devices)
    devices.update(pid.id, actions_again="start_over")
    action(devices, pid, "Beside", no_wait=True)
    action(devices, pid, "After")
    act.does["Beside"], go, ended = held()
    await daemon.start()
    await running(daemon, pid)
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: sorted(names(act)) == ["After", "Beside"])
    await eventually(lambda: not daemon._lists[pid.id].running())
    # The list is through, the one beside it still runs: a start over ends that too, and it runs again
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: ended == ["stopped"])
    await eventually(lambda: names(act).count("After") == 2 and names(act).count("Beside") == 2)
    assert "PID: Its Actions are started over" in told() and "left out" not in told()
    # And so does one while the list runs
    act.does["After"], after_go, after_ended = held()
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: names(act).count("After") == 3 and ended == ["stopped"] * 2)
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: ended == ["stopped"] * 3 and after_ended == ["stopped"])
    after_go.set()
    go.set()
    await eventually(lambda: names(act).count("Beside") == 4 and "PID: Beside: let go" in told())


async def test_one_beside_that_outlives_its_list_is_left_out_of_the_next_run_and_ended_with_the_rest(
    daemon, devices, valves, acts, act, told
):
    pid = function(devices)
    action(devices, pid, "Beside", no_wait=True)
    action(devices, pid, "After")
    act.does["Beside"], _, ended = held()
    await daemon.start()
    await running(daemon, pid)
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: sorted(names(act)) == ["After", "Beside"])
    await eventually(lambda: not daemon._lists[pid.id].running())
    # Nothing is started over here: the list is through, so it runs again, without the one that still runs
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: names(act).count("After") == 2)
    assert "Beside: left out: it's still busy with its last run" in told() and ended == []
    await eventually(lambda: not daemon._lists[pid.id].running())
    # Its Function fails: the one from two runs ago is told that its run is over, too
    daemon._lists[pid.id].stop_runs()
    await eventually(lambda: ended == ["stopped"])
    assert daemon.status_of(pid.id).state == "running"


async def test_starting_one_list_over_leaves_the_others_and_a_run_by_hand_alone(
    daemon, devices, valves, make, act, told
):
    declared = '"actions": [{"id": "high", "label": "Too high"}, {"id": "low", "label": "Too low"}],'
    make(declared=declared)
    pid = function(devices)
    devices.update(pid.id, actions_again="start_over")
    action(devices, pid, "Cool", action_list="high", no_wait=True)
    quick = action(devices, pid, "Quick", action_list="low")
    action(devices, pid, "Heat", action_list="low")
    act.does["Cool"], cool_go, cool_ended = held()
    act.does["Heat"], heat_go, heat_ended = held()
    await daemon.start()
    await running(daemon, pid)
    assert await daemon.run_actions(pid.id, "high") and await daemon.run_actions(pid.id, "low")
    await eventually(lambda: sorted(names(act)) == ["Cool", "Heat", "Quick"])
    # Quick has done its part in the list. It's run by hand, which is no part of the list's run
    act.does["Quick"], quick_go, quick_ended = held()
    by_hand = asyncio.create_task(daemon.run_action(quick.id))
    await eventually(lambda: names(act).count("Quick") == 2)
    assert await daemon.run_actions(pid.id, "low")
    await eventually(lambda: heat_ended == ["stopped"] and names(act).count("Heat") == 2)
    await asyncio.sleep(0.1)
    # Only what the list's own run began was ended
    assert cool_ended == [] and quick_ended == []
    assert "PID: Quick: left out: it's still busy with its last run" in told()
    for go in (cool_go, quick_go, heat_go):
        go.set()
    assert await by_hand == "let go"
    await eventually(lambda: "PID: Cool: let go" in told() and "PID: Heat: let go" in told())


async def test_a_list_ends_at_an_action_that_is_changed_in_the_middle_of_its_run(
    daemon, devices, valves, acts, act, told
):
    pid = function(devices)
    waits = action(devices, pid, "Waits")
    action(devices, pid, "After")
    action(devices, pid, "Beside", no_wait=True)
    act.does["Waits"], _, ended = held()
    await daemon.start()
    await running(daemon, pid)
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: names(act) == ["Waits"])
    devices.update(waits.id, options={"seconds": 3})
    await daemon.reload(waits.id)
    await eventually(lambda: not daemon._lists[pid.id].running())
    # What comes after a wait doesn't come early
    assert ended == ["stopped"] and names(act) == ["Waits"]
    assert "PID: Waits: its run was ended: it was changed, moved or stopped while it ran" in told()
    assert "PID: The Actions after Waits aren't run this time" in told()
    # The next run is whole again, with the Action as it is now
    act.does["Waits"] = lambda self, values: f"waited {self.options.seconds:g}"
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: sorted(names(act)) == ["After", "Beside", "Waits", "Waits"])
    assert "PID: Waits: waited 3" in told()


async def test_a_list_started_over_very_often_is_slowed(daemon, devices, valves, acts, act, told, monkeypatch):
    monkeypatch.setattr(actions, "OVER_OFTEN", 3)
    monkeypatch.setattr(actions, "OVER_SECONDS", 0.5)
    monkeypatch.setattr(actions, "OVER_SLOWED_TO", 0.3)
    monkeypatch.setattr(actions, "END_WAIT", 0.2)
    pid = function(devices)
    devices.update(pid.id, actions_again="start_over")
    action(devices, pid, "Long")
    act.does["Long"], go, _ = held()
    await daemon.start()
    await running(daemon, pid)
    assert await daemon.run_actions(pid.id)
    loop, later = asyncio.get_running_loop(), []
    call_later = loop.call_later

    def counted(delay, callback, *given):
        later.append(getattr(callback, "__name__", ""))
        return call_later(delay, callback, *given)

    monkeypatch.setattr(loop, "call_later", counted)
    started = [await daemon.run_actions(pid.id) for _ in range(8)]
    # The first ones start it over, then it's once in a while
    assert started[:3] == [True, True, True] and started.count(True) == 4
    assert daemon.status_of(pid.id).note == actions.OVER_TEXT and told().count(actions.OVER_TEXT) == 1
    # However often it's asked, one timer looks at it again
    assert later.count("_look_again") == 1
    monkeypatch.setattr(loop, "call_later", call_later)
    # Something else that's said of it isn't taken back with this, nor the other way round
    runner = daemon._runners[pid.id]
    runner.remark("asks", "Asked a lot")
    assert daemon.status_of(pid.id).note == f"{actions.OVER_TEXT}. Asked a lot"
    runner.remark("asks", "")
    assert daemon.status_of(pid.id).note == actions.OVER_TEXT
    await asyncio.sleep(0.35)
    assert await daemon.run_actions(pid.id) is True
    assert await daemon.run_actions(pid.id) is False
    # Once it's asked less, it's as before
    await eventually(lambda: daemon.status_of(pid.id).note == "")
    assert await daemon.run_actions(pid.id) is True
    go.set()


async def test_a_function_can_have_several_lists(daemon, devices, valves, make, act, told):
    declared = '"actions": [{"id": "high", "label": "Too high"}, {"id": "low", "label": "Too low"}],'
    steered = make(declared=declared)
    pid = function(devices)
    action(devices, pid, "Cool", action_list="high")
    action(devices, pid, "Heat", action_list="low")
    action(devices, pid, "Tell", action_list="low")
    act.does["Cool"], go, _ = held()
    problems = []

    def asks(self):
        self.run_actions("high", value=30)
        self.run_actions("low", value=10)
        for which in ("", "middle"):
            try:
                self.run_actions(which)
            except ModuleError as error:
                problems.append(str(error))

    steered.does["PID"] = once(asks)
    await daemon.start()
    # One list doesn't wait for the other
    await eventually(lambda: sorted(names(act)) == ["Cool", "Heat", "Tell"])
    assert problems == [
        "PID has several lists of Actions: run_actions() says which",
        "PID has no list of Actions called middle",
    ]
    await eventually(lambda: not daemon._lists[pid.id].running("low"))
    assert daemon._lists[pid.id].running("high")
    assert await daemon.run_actions(pid.id, "low") is True
    with pytest.raises(ModuleError, match="has no list of Actions called other"):
        await daemon.run_actions(pid.id, "other")
    go.set()


async def test_a_function_without_actions_cant_run_any(daemon, devices, valves, steered, told):
    pid = function(devices)
    problems = []

    def asks(self):
        try:
            self.run_actions()
        except ModuleError as error:
            problems.append(str(error))

    steered.does["PID"] = once(asks)
    await daemon.start()
    await eventually(lambda: problems)
    assert problems == ["PID has no Actions to run"]
    with pytest.raises(LookupError, match="isn't running, or has no Actions"):
        await daemon.run_actions(pid.id)
    with pytest.raises(LookupError):
        await daemon.run_actions("nothing")


def switches(state="on", duration=None, answers=None):
    """What a run does to switch the channel in its options. What goes wrong is put in ``answers``."""

    def does(self, values):
        try:
            answer = self.outputs.set(self.options.valve, state, duration=duration)
        except ModuleError as error:
            if answers is None:
                raise
            answers.append(str(error))
            return "refused"
        return f"{state}: {answer.state}"

    return does


async def test_what_an_action_asks_for_is_its_functions_request(daemon, devices, valves, acts, act, told):
    fan, tank = add(devices, "Fan"), add(devices)
    pid = function(devices, fan=on(fan.channels[0]))
    acts.does["PID"] = lambda self: self.outputs.set(self.options.fan, "on")
    action(devices, pid, "Open", valve=on(tank.channels[0]))
    action(devices, pid, "Close", valve=on(tank.channels[0]), enabled=False)
    act.does["Open"], act.does["Close"] = switches("on"), switches("off")
    await daemon.start()
    await at(daemon, fan, "on")
    assert await daemon.run_actions(pid.id)
    await at(daemon, tank, "on", by="PID")
    assert wanted(daemon, tank)["by"] == ["PID"]
    # It has no end, and the Function's own runs don't take it away: they ask for what they control
    before = len(acts.runs)
    await eventually(lambda: len(acts.runs) >= before + 3)
    assert state_of(daemon, tank).state == "on"
    assert "Open: on: done" in told()
    # Deactivating the Function ends it, like everything else the Function asks for
    devices.update(pid.id, enabled=False)
    await daemon.reload(pid.id)
    await at(daemon, tank, "off")
    await at(daemon, fan, "off")
    assert wanted(daemon, tank)["by"] == []


async def test_nothing_of_a_list_switches_once_its_function_is_deactivated(daemon, devices, valves, acts, act, told):
    tank = add(devices)
    pid = function(devices)
    action(devices, pid, "Open", valve=on(tank.channels[0]))
    hold = action(devices, pid, "Hold", valve=on(tank.channels[1]))
    action(devices, pid, "Drain", valve=on(tank.channels[1]))
    waits, _, ended = held()
    answers = []

    def holds(self, values):
        waits(self, values)
        return switches("on", answers=answers)(self, values)

    act.does["Open"], act.does["Hold"], act.does["Drain"] = switches("on"), holds, switches("on")
    await daemon.start()
    await running(daemon, pid)
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: names(act) == ["Open", "Hold"])
    await at(daemon, tank, "on")
    devices.update(pid.id, enabled=False)
    await daemon.reload(pid.id)
    # The one that was at it was told to stop, and what it asks for then is refused
    assert ended == ["stopped"]
    await eventually(lambda: answers)
    assert answers == ["PID was stopped: it can't switch anything any more"]
    await at(daemon, tank, "off")
    assert state_of(daemon, tank, 1).state == "off" and names(act) == ["Open", "Hold"]
    # Its Actions stopped with it
    assert daemon.status_of(hold.id) is None and sorted(act.teardowns) == ["Hold", "Open"]
    assert not [one for one in daemon._runners.values() if one.device.kind == "action"]
    with pytest.raises(LookupError):
        await daemon.run_actions(pid.id)
    # Activated again, they run again
    devices.update(pid.id, enabled=True)
    await daemon.reload(pid.id)
    act.does["Hold"] = switches("off")
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: names(act)[2:] == ["Open", "Hold", "Drain"])
    await at(daemon, tank, "on", number=1)


async def test_a_list_ends_when_its_function_is_deleted_or_started_again(daemon, devices, valves, acts, act, told):
    pid = function(devices)
    hold = action(devices, pid, "Hold")
    action(devices, pid, "After")
    act.does["Hold"], go, ended = held()
    await daemon.start()
    await running(daemon, pid)
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: names(act) == ["Hold"])
    before = daemon._runners[hold.id]
    # Other settings: its module is started again, and so are its Actions
    devices.update(pid.id, options={"size": 2})
    await daemon.reload(pid.id)
    assert ended == ["stopped"] and names(act) == ["Hold"]
    await running(daemon, pid)
    assert daemon._runners[hold.id] is not before and act.teardowns == ["Hold"]
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: names(act) == ["Hold", "Hold"])
    assert act.setups == ["Hold", "Hold"]

    devices.delete(pid.id)
    await daemon.reload(pid.id)
    assert ended == ["stopped", "stopped"] and names(act) == ["Hold", "Hold"]
    assert daemon._runners == {} and daemon._lists == {} and daemon._parent_of == {} and daemon._actions_as == {}
    assert daemon.status_of(hold.id) is None
    with pytest.raises(LookupError, match="No such Action"):
        await daemon.run_action(hold.id)


async def test_while_its_function_fails_its_actions_switch_nothing(daemon, devices, valves, acts, act, told):
    tank = add(devices)
    pid = function(devices)
    action(devices, pid, "Open", valve=on(tank.channels[0]))
    action(devices, pid, "Hold")
    action(devices, pid, "After")
    answers = []
    act.does["Open"] = switches("on", duration=60, answers=answers)
    act.does["Hold"], go, ended = held()
    await daemon.start()
    await running(daemon, pid)
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: names(act) == ["Open", "Hold"])
    await at(daemon, tank, "on")

    def fails(self):
        raise ModuleError("The sensor is gone")

    acts.does["PID"] = fails
    # At its second failure in a row its requests end, its Actions' too, and the list that runs
    await at(daemon, tank, "off")
    await eventually(lambda: ended == ["stopped"])
    assert names(act) == ["Open", "Hold"]
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: answers)
    assert answers == ["PID is failing: its Actions switch nothing until it works again"]
    assert state_of(daemon, tank).state == "off"
    go.set()

    # A list its own run asks for while it fails is started once it works
    before = len(act.ran)
    asked = []

    def asks(self):
        asked.append(self.run_actions(value=1))
        if len(asked) < 3:
            raise ModuleError("The sensor is still gone")

    acts.does["PID"] = asks
    await eventually(lambda: len(asked) >= 3)
    await at(daemon, tank, "on")
    assert asked[:3] == [True, True, True]
    # Not for the runs that failed
    assert names(act)[before:].count("Open") == 1


async def test_an_action_cant_switch_a_channel_its_function_controls(daemon, devices, valves, acts, act, told):
    tank = add(devices)
    pid = function(devices)
    other = function(devices, "Other", fan=on(tank.channels[1]))
    # Refused when it's saved
    with pytest.raises(InvalidOptions) as error:
        devices.add("action", "act", parent_id=other.id, options={"valve": on(tank.channels[1])})
    assert error.value.errors == {"valve": "Other controls this channel itself: its own Actions can't switch it"}
    opens = action(devices, other, "Opens", valve=on(tank.channels[0]))
    with pytest.raises(InvalidOptions):
        devices.update(opens.id, options={"valve": on(tank.channels[1])})
    # Another Function's Action can ask for it, like that Function
    action(devices, pid, "Open", valve=on(tank.channels[1]))
    # And when it runs: the Function's settings can change after the Action was saved
    act.does["Opens"] = act.does["Open"] = switches("on", duration=60)
    devices.update(other.id, options={"fan": on(tank.channels[0])})
    await daemon.start()
    await running(daemon, other)
    assert await daemon.run_actions(other.id)
    await eventually(
        lambda: "Opens: failed: Other controls Tank: Inlet itself: its own Actions can't switch it" in told()
    )
    assert state_of(daemon, tank).state == "off"
    assert await daemon.run_actions(pid.id)
    await at(daemon, tank, "on", number=1)


async def test_an_action_activates_and_commands_the_devices_chosen_in_its_options(
    daemon, devices, valves, acts, act, told
):
    pid, other = function(devices), function(devices, "Other", enabled=False)
    probe = devices.add("input", "probe", name="Probe")
    said = []
    starts = action(devices, pid, "Starts", other={"device": other.id})
    action(devices, pid, "Raises", other={"device": other.id})
    action(devices, pid, "Reaches", other={"device": other.id})
    act.does["Starts"] = lambda self, values: f"changed: {self.devices.activate(self.options.other)}"
    act.does["Raises"] = lambda self, values: said.append(self.devices.command(self.options.other, "raise_it", by=2))

    def reaches(self, values):
        for ask in (
            lambda: self.devices.activate(probe.id),
            lambda: self.devices.command(probe.id, "measure"),
            lambda: self.devices.command(self.options.other, "nothing"),
            lambda: self.devices.command(self.options.other, "raise_it", by=200),
            lambda: self.devices.command(self.options.other, "fails"),
            lambda: self.devices.activate(self.options.other, "yes"),
        ):
            try:
                ask()
            except ModuleError as error:
                said.append(str(error))

    act.does["Reaches"] = reaches
    await daemon.start()
    await running(daemon, pid)
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: len(said) == 7)
    # The device ran when the Action went on: activating waits for it
    assert daemon.status_of(other.id).state == "running" and devices.get(other.id).enabled
    assert said[0] == "Raised by 2" and daemon.status_of(other.id).doing == "Raised by 2"
    assert said[1:3] == [context.NOT_CHOSEN, context.NOT_CHOSEN]
    assert said[3] == "Other has no command nothing"
    assert said[4].startswith("The command's fields aren't right: by:")
    assert said[5] == "ValueError: broken" and daemon.status_of(other.id).state == "running"
    assert said[6] == "A device is activated or deactivated: active is True or False"
    assert daemon.status_of(probe.id) is None and not devices.get(probe.id).enabled
    # Who did it is in the device's own log
    assert "Other: Activated by the action Starts of PID" in told()
    assert "Other: Raise, by the action Raises of PID" in told()
    assert "PID: Starts: changed: True" in told()
    # Activating what's active already does nothing: it isn't started again, and nothing is said of it
    runs, get, read = daemon._runners[other.id], devices.get, []
    devices.get = lambda device_id, *given, **named: read.append(device_id) or get(device_id, *given, **named)
    assert await daemon.run_action(starts.id) == "changed: False"
    devices.get = get
    assert daemon._runners[other.id] is runs and told().count("Other: Activated by") == 1
    # The daemon knows that of a device that runs, however often it's asked: the database isn't
    assert other.id not in read

    act.does["Starts"] = lambda self, values: f"changed: {self.devices.activate(self.options.other, False)}"
    assert await daemon.run_action(starts.id) == "changed: True"
    assert daemon.status_of(other.id) is None and not devices.get(other.id).enabled
    assert "Other: Deactivated by the action Starts of PID" in told()
    assert await daemon.run_action(starts.id) == "changed: False"
    assert told().count("Other: Deactivated by") == 1


NEEDY = """
from mycodo.module import Function

MODULE = {
    "kind": "function",
    "id": "needy",
    "name": "Needy",
    "period": 1,
    "options": [{"id": "level", "type": "number", "label": "Level", "required": True}],
}


class Needy(Function):
    def run(self):
        pass
"""


async def test_a_device_isnt_activated_without_what_it_needs(
    daemon, devices, valves, acts, act, told, registry, write_module
):
    registry.add_file(write_module(NEEDY, "needy.py"), "builtin")
    pid = function(devices)
    # A Function that isn't set up: activating it by hand is refused too
    blank = devices.add("function", "needy", name="Blank")
    starts = action(devices, pid, "Starts", other={"device": blank.id})
    act.does["Starts"] = lambda self, values: self.devices.activate(self.options.other)
    await daemon.start()
    await running(daemon, pid)
    with pytest.raises(ModuleError, match="Set these options first: level"):
        await daemon.run_action(starts.id)
    assert not devices.get(blank.id).enabled and daemon.status_of(starts.id).state == "error"


async def test_a_device_doesnt_command_itself_and_too_many_asks_are_refused(
    daemon, devices, valves, acts, act, told, monkeypatch
):
    monkeypatch.setattr(daemon_module, "ASKS_MOST", 3)
    monkeypatch.setattr(daemon_module, "ASKS_SECONDS", 0.4)
    pid, other = function(devices), function(devices, "Other")
    loops = action(devices, pid, "Loops", other={"device": other.id})
    loops = devices.update(loops.id, options={"other": {"device": loops.id}})
    many = action(devices, pid, "Many", other={"device": other.id})
    said = []
    act.does["Loops"] = lambda self, values: self.devices.command(self.options.other, "anything")

    def asks(self, values):
        for _ in range(5):
            try:
                said.append(self.devices.command(self.options.other, "raise_it", by=1))
            except ModuleError as error:
                said.append(str(error))

    act.does["Many"] = asks
    await daemon.start()
    await running(daemon, other)
    with pytest.raises(ModuleError, match="A device's own commands are its methods"):
        await daemon.run_action(loops.id)
    await daemon.run_action(many.id)
    assert said == ["Raised by 1"] * 3 + [daemon_module.ASKS_TEXT] * 2
    # Said on the page of the device that's asked so often, until it's less
    assert daemon.status_of(other.id).note == daemon_module.ASKS_TEXT
    assert told().count(f"Other: {daemon_module.ASKS_TEXT}") == 1
    await eventually(lambda: daemon.status_of(other.id).note == "")
    # Nothing is kept of it once its times are over
    await eventually(lambda: daemon._asked_by_modules == {} and daemon._asks_looked_at == {})
    # Those of the last moments still count
    await asyncio.sleep(0.45)
    await daemon.run_action(many.id)
    assert said[5:8] == ["Raised by 1"] * 3


async def test_an_action_that_deactivates_its_own_function_ends_the_list(daemon, devices, valves, acts, act, told):
    tank = add(devices)
    pid = function(devices)
    action(devices, pid, "Open", valve=on(tank.channels[0]))
    action(devices, pid, "Ends", other={"device": pid.id})
    action(devices, pid, "After")
    act.does["Open"] = switches("on")
    act.does["Ends"] = lambda self, values: self.devices.activate(self.options.other, False)
    await daemon.start()
    await running(daemon, pid)
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: daemon.status_of(pid.id) is None)
    assert names(act) == ["Open", "Ends"] and not devices.get(pid.id).enabled
    await at(daemon, tank, "off")
    await eventually(lambda: not [one for one in daemon._runners.values() if one.device.kind == "action"])
    assert "PID: Deactivated by the action Ends of PID" in told()
    # Not what its own run came to, "Ends: True": that run can be ended before it has said so


async def test_actions_are_taken_up_as_theyre_added_changed_moved_and_deleted(daemon, devices, valves, acts, act, told):
    pid = function(devices)
    first, second = action(devices, pid, "First"), action(devices, pid, "Second")
    act.does["First"], go, ended = held()
    await daemon.start()
    await running(daemon, pid)
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: names(act) == ["First"])
    # While the list runs: one is added, and the one that's next is deleted
    third = action(devices, pid, "Third")
    await daemon.reload(third.id)
    devices.delete(second.id)
    await daemon.reload(second.id)
    assert ended == [] and daemon.status_of(third.id).state == "running" and daemon.status_of(second.id) is None
    go.set()
    await eventually(lambda: not daemon._lists[pid.id].running())
    # The run went on with what's left of what it began with
    assert names(act) == ["First"]
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: names(act) == ["First", "First", "Third"])

    # Moved before the other, and the other set up another way: each time that one alone is started again
    before = daemon._runners[first.id]
    devices.update(third.id, position=-1)
    await daemon.reload(third.id)
    assert daemon._runners[first.id] is before and act.teardowns == ["Third"]
    before = daemon._runners[third.id]
    devices.update(first.id, options={"seconds": 5})
    await daemon.reload(first.id)
    assert daemon._runners[third.id] is before and act.teardowns == ["Third", "First"]
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: names(act)[3:] == ["Third", "First"])
    assert act.setups.count("First") == 2 and act.setups.count("Third") == 2

    # Deactivated: it isn't run, and neither is it "Run now"
    devices.update(first.id, enabled=False)
    await daemon.reload(first.id)
    assert daemon.status_of(first.id) is None
    with pytest.raises(LookupError, match="The Action isn't active"):
        await daemon.run_action(first.id)
    assert await daemon.run_action(third.id, by="a user") == "done"
    assert "PID: Third: done, by a user" in told()


async def test_a_change_of_actions_the_daemon_wasnt_told_of_is_taken_up(daemon, devices, valves, acts, act, told):
    pid = function(devices)
    first = action(devices, pid, "First")
    await daemon.start()
    await running(daemon, pid)
    function_runner, first_runner = daemon._runners[pid.id], daemon._runners[first.id]
    await daemon.check_for_changes()
    assert daemon._runners[first.id] is first_runner
    second = action(devices, pid, "Second")
    devices.update(second.id, position=-1)
    await daemon.check_for_changes()
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: names(act) == ["Second", "First"])
    devices.delete(first.id)
    devices.update(second.id, no_wait=True)
    await daemon.check_for_changes()
    assert daemon.status_of(first.id) is None and first.id not in daemon._parent_of
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: names(act) == ["Second", "First", "Second"])
    # Its Function went on all the while
    assert daemon._runners[pid.id] is function_runner


async def test_an_action_whose_module_is_missing_is_said_and_left_out(
    daemon, devices, valves, acts, act, told, database
):
    pid = function(devices)
    first = action(devices, pid, "First")
    action(devices, pid, "Second")
    with database.write() as session:
        session.get(Device, first.id).module = "removed_module"
    await daemon.start()
    await running(daemon, pid)
    status = daemon.status_of(first.id)
    assert status.state == "error" and "The module removed_module isn't installed" in status.message
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: names(act) == ["Second"])
    assert "PID: An Action wasn't run: The module removed_module isn't installed, or its file can't be used" in told()
    with pytest.raises(LookupError, match="isn't installed"):
        await daemon.run_action(first.id)
    # Tried again when its Actions are taken up: its module is there now
    with database.write() as session:
        session.get(Device, first.id).module = "act"
    await daemon.reload(pid.id)
    assert daemon.status_of(first.id).state == "running"


async def test_an_inputs_actions_run_with_what_it_measured(daemon, devices, valves, act, told, registry):
    calls = registry.find("input", "probe").cls.calls
    tank = add(devices)
    probe = devices.add("input", "probe", name="Probe")
    probe = devices.update(probe.id, enabled=True)
    tells = action(devices, probe, "Tell", valve=on(tank.channels[0]))
    waits, go, _ = held()

    def does(self, values):
        self.outputs.set(self.options.valve, "on")
        return waits(self, values)

    act.does["Tell"] = does
    await daemon.start()
    await eventually(lambda: names(act) == ["Tell"])
    values = act.ran[0][1]
    assert values["name"] == "Probe" and values["value"] == pytest.approx(100.0) and values["unit"] == "°C"
    assert values["values"] == {0: pytest.approx(100.0), 1: 55.0}
    assert values["message"] == "Temperature 100 °C, Humidity 55 %"
    # It switches like a user would, and its name is what switched the channel
    await at(daemon, tank, "on", by="the action Tell of Probe")
    assert daemon.status_of(tells.id).state == "running"
    # The Input measures on while its Actions run: they're not started again until they're done
    before = len(calls)
    await eventually(lambda: len(calls) >= before + 4)
    assert names(act) == ["Tell"]
    assert told().count("Probe: Its Actions still run: they're not started again until they're done") == 1
    go.set()
    await eventually(lambda: len(act.ran) >= 3)
    # Deactivated with their Input
    devices.update(probe.id, enabled=False)
    await daemon.reload(probe.id)
    assert daemon.status_of(tells.id) is None and probe.id not in daemon._lists


LOGGER = """
from datetime import UTC, datetime, timedelta

from mycodo.module import Input

MODULE = {
    "kind": "input",
    "id": "logger",
    "name": "Logger",
    "listens": True,
    "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}],
}


class Logger(Input):
    def listen(self):
        begin = datetime(2026, 12, 1, tzinfo=UTC)
        for hour in range(5):
            self.store({0: float(hour)}, begin + timedelta(hours=hour), late=hour < 4)
        while not self.stopping:
            self.sleep(0.02)
"""


async def test_values_that_came_late_are_recorded_and_run_nothing(
    daemon, devices, act, make, registry, write_module, store
):
    registry.add_file(write_module(LOGGER, "logger.py"), "builtin")
    assert registry.problems == {}
    steered = make("reacts", '"on_change": True,', CHANGED)
    logger = devices.add("input", "logger", name="Logger")
    action(devices, logger, "Tell")
    level = logger.measurements[0].id
    follows = function(devices, module="reacts", period=None, level={"measurement": level})
    await daemon.start()
    await running(daemon, follows)
    # Only now: it stores its values once, and Inputs are started before Functions
    devices.update(logger.id, enabled=True)
    await daemon.reload(logger.id)
    await eventually(lambda: act.ran and steered.changes)
    await asyncio.sleep(0.1)
    assert [(name, values["value"], values["time"]) for name, values in act.ran] == [
        ("Tell", 4.0, datetime(2026, 12, 1, 4, tzinfo=UTC))
    ]
    assert [change.value for change in steered.changes] == [4.0]
    # All of them are recorded
    await daemon.writer.flush()
    assert list(store._series[level].values()) == [0.0, 1.0, 2.0, 3.0, 4.0]
    assert daemon.writer.latest(level).value == 4.0


async def test_actions_are_run_through_the_daemons_api(daemon, devices, valves, acts, act, told):
    pid, idle = function(devices), function(devices, "Idle", enabled=False)
    first = action(devices, pid, "First")
    off = action(devices, pid, "Off", enabled=False)
    act.does["First"] = lambda self, values: "did it"
    await daemon.start()
    await running(daemon, pid)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(create_app(daemon)), base_url="http://daemon") as client:

        async def ask(path, **asked):
            answer = await client.post(path, json=asked)
            return answer.status_code, answer.json()

        assert await ask(f"/devices/{pid.id}/actions/run", by="kyle") == (200, {"started": True})
        await eventually(lambda: "PID: First: did it" in told())
        assert "PID: Its Actions are run, by kyle" in told()
        assert await ask(f"/devices/{idle.id}/actions/run") == (
            404,
            {"error": "The device isn't running, or has no Actions"},
        )
        assert (await ask(f"/devices/{pid.id}/actions/run", list="other"))[0] == 502
        assert await ask(f"/devices/{first.id}/run", by="kyle") == (200, {"said": "did it"})
        assert "PID: First: did it, by kyle" in told()
        assert await ask(f"/devices/{off.id}/run") == (404, {"error": "The Action isn't active"})
        assert await ask(f"/devices/{pid.id}/run") == (404, {"error": "No such Action"})

        def fails(self, values):
            raise ModuleError("The pump didn't answer")

        act.does["First"] = fails
        assert await ask(f"/devices/{first.id}/run") == (502, {"error": "The pump didn't answer"})
        # Not waited for: a run can take an hour. What it did is a line of the log all the same
        act.does["First"], go, _ = held()
        assert await ask(f"/devices/{first.id}/run", by="kyle", wait=False) == (200, {"started": True})
        await eventually(lambda: names(act).count("First") == 4)
        assert (await ask(f"/devices/{first.id}/run", wait=False))[0] == 502
        assert "PID: First: left out: it's still busy with its last run" in told()
        go.set()
        await eventually(lambda: "PID: First: let go, by kyle" in told())


async def test_a_run_by_hand_goes_on_when_nobody_waits_for_it_any_more(daemon, devices, valves, acts, act, told):
    pid = function(devices)
    first = action(devices, pid, "First")
    act.does["First"], go, ended = held()
    await daemon.start()
    await running(daemon, pid)
    asked = asyncio.create_task(daemon.run_action(first.id, by="kyle"))
    await eventually(lambda: names(act) == ["First"])
    # The page was closed, or its request given up
    asked.cancel()
    await asyncio.gather(asked, return_exceptions=True)
    await asyncio.sleep(0.1)
    assert ended == [] and daemon._runners[first.id].busy
    go.set()
    await eventually(lambda: "PID: First: let go, by kyle" in told())
    assert ended == ["let go"]
    # It ends with its Action, and whoever waits is told
    act.does["First"], _, ended = held()
    asked = asyncio.create_task(daemon.run_action(first.id, by="kyle"))
    await eventually(lambda: names(act) == ["First"] * 2)
    devices.update(first.id, enabled=False)
    await daemon.reload(first.id)
    with pytest.raises(ModuleError, match="First was stopped"):
        await asked
    assert ended == ["stopped"]
    assert "PID: First: its run, by kyle was ended: it was changed, moved or stopped while it ran" in told()


async def test_what_nobody_foresaw_in_a_lists_run_is_said(daemon, devices, valves, acts, act, told, monkeypatch):
    pid = function(devices)
    waits = action(devices, pid, "Waits")
    act.does["Waits"], _, ended = held()
    await daemon.start()
    await running(daemon, pid)
    lists = daemon._lists[pid.id]
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: names(act) == ["Waits"])
    # Changed in the middle of its run, and nothing comes after it: nothing is said of what isn't run
    devices.update(waits.id, options={"seconds": 3})
    await daemon.reload(waits.id)
    await eventually(lambda: not lists.running())
    assert "PID: Waits: its run was ended" in told() and "aren't run this time" not in told()

    async def breaks(*given):
        raise RuntimeError("Something nobody thought of")

    monkeypatch.setattr(lists, "_one", breaks)
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: "PID: Its Actions ended with something unforeseen: RuntimeError: Something" in told())


async def test_stopping_mycodo_ends_what_its_actions_are_in_the_middle_of(daemon, devices, valves, acts, act, told):
    tank = add(devices)
    pid = function(devices)
    action(devices, pid, "Open", valve=on(tank.channels[0]))
    action(devices, pid, "Hold")
    action(devices, pid, "After")
    act.does["Open"] = switches("on")
    act.does["Hold"], _, ended = held()
    await daemon.start()
    await running(daemon, pid)
    assert await daemon.run_actions(pid.id)
    await eventually(lambda: names(act) == ["Open", "Hold"])
    began = asyncio.get_running_loop().time()
    await daemon.stop()
    assert asyncio.get_running_loop().time() - began < 3
    assert ended == ["stopped"] and names(act) == ["Open", "Hold"]
    assert sorted(act.teardowns) == ["Hold", "Open"]


async def test_what_an_action_asked_for_stays_when_its_function_first_knows_what_it_wants(
    daemon, devices, valves, acts, act, told
):
    fan, tank = add(devices, "Fan"), add(devices)
    pid = function(devices, fan=on(fan.channels[0]))
    opens = action(devices, pid, "Open", valve=on(tank.channels[0]))
    act.does["Open"] = switches("on")
    go = threading.Event()

    def first(self):
        go.wait(10)
        self.outputs.set(self.options.fan, "on")

    acts.does["PID"] = first
    await daemon.start()
    await eventually(lambda: acts.runs)
    # The Function's first run is still at it
    assert await daemon.run_action(opens.id) == "on: done"
    await at(daemon, tank, "on", by="PID")
    go.set()
    await at(daemon, fan, "on")
    # What that run didn't ask for ends with it: its own requests from before, not its Action's
    await ran(acts, 2)
    assert state_of(daemon, tank).state == "on" and wanted(daemon, tank)["by"] == ["PID"]


async def test_what_goes_on_in_steps_doesnt_ask_over_someone_else(daemon, devices, valves, acts, act, told):
    tank = add(devices)
    dimmer = tank.channels[2]
    pid = function(devices)
    first = action(devices, pid, "First", valve=on(dimmer))
    second = action(devices, pid, "Second", valve=on(dimmer))
    other = function(devices, "Other")
    theirs = action(devices, other, "Theirs", valve=on(dimmer))
    said = []

    async def asks(one, amount, duration=None):
        act.does[one.name] = lambda self, values: str(
            self.outputs.set(self.options.valve, amount=amount, duration=duration)
        )
        await daemon.run_action(one.id)

    async def goes_on(one, amount):
        def does(self, values):
            answer = self.outputs.set(self.options.valve, amount=amount, going_on=True)
            said.append(answer.why if answer.state == "taken_over" else answer.state)

        act.does[one.name] = does
        await daemon.run_action(one.id)
        return said[-1]

    await daemon.start()
    await running(daemon, pid)
    await running(daemon, other)
    # Nothing before it asked, and then it's what its Function asks for
    assert await goes_on(first, 40) == "done" and await goes_on(first, 45) == "done"
    await asks(second, 60)
    assert await goes_on(first, 50) == "PID asks for something else by now"
    assert state_of(daemon, tank, 2).amount == 60.0
    # Also when it's the same that's asked for
    await asks(first, 60)
    assert await goes_on(second, 60) == "PID asks for something else by now"
    await asks(second, 60)
    # A manual override, by whoever set it
    await daemon.override(dimmer.id, state="off", duration=60, by="kyle")
    assert await goes_on(second, 65) == "kyle set a manual override"
    await daemon.give_back(dimmer.id)
    await eventually(lambda: state_of(daemon, tank, 2).amount == 60.0)
    # What it asked for with a time is over
    await asks(second, 30, duration=0.2)
    await asyncio.sleep(0.3)
    assert await goes_on(second, 35) == "what it asked for has ended"
    # Who took over is said: a user who switched it, or another Function whose Action asked
    await asks(second, 30)
    await daemon.switch(dimmer.id, amount=80, by="kyle")
    assert await goes_on(second, 35) == "kyle switched it"
    assert state_of(daemon, tank, 2).amount == 80.0
    await asks(second, 30)
    await asks(theirs, 70)
    assert await goes_on(second, 35) == "Other asked for something else"
    assert state_of(daemon, tank, 2).amount == 70.0
    # Asked anew, it counts again
    await asks(second, 30)
    assert await goes_on(second, 35) == "done"


@pytest.mark.parametrize("who", ["another Action", "a user", "nobody"])
async def test_whats_replaced_while_its_done_is_answered_so(daemon, devices, valves, acts, act, who):
    """Not with what became of the other one: a slow relay takes its time for both."""
    tank = add(devices)
    valve = tank.channels[0]
    pid = function(devices)
    first = action(devices, pid, "First", valve=on(valve))
    second = action(devices, pid, "Second", valve=on(valve))
    said = {}

    def asks(name, state, duration=None):
        def does(self, values):
            answer = self.outputs.set(self.options.valve, state, duration=duration)
            said[name] = (answer.state, answer.why)

        return does

    act.does["First"] = asks("First", "on", 0.1 if who == "nobody" else None)
    act.does["Second"] = asks("Second", "off")
    await daemon.start()
    await running(daemon, pid)
    await running(daemon, tank)
    valves.delay = 0.3
    under_way = asyncio.create_task(daemon.run_action(first.id))
    await eventually(lambda: daemon.sharing.asked(valve.id, pid.id))
    if who == "another Action":
        await daemon.run_action(second.id)
    elif who == "a user":
        await daemon.switch(valve.id, state="off", by="kyle")
    await under_way
    # What only had its time isn't replaced
    why = {"another Action": "PID asks for something else by now", "a user": "kyle switched it"}.get(who)
    assert said["First"] == ("taken_over", why) if why else said["First"][0] != "taken_over"
    if who == "another Action":
        assert said["Second"][0] == "done"


async def test_a_parents_actions_are_taken_up_when_taking_it_up_fails(daemon, devices, valves, acts, act, monkeypatch):
    pid = function(devices)
    first = action(devices, pid, "First")
    await daemon.start()
    await running(daemon, pid)
    assert await daemon.run_action(first.id) == "done"
    reload = daemon._reload

    async def fails(device_id):
        await reload(device_id)
        raise OSError("The disk is full")

    monkeypatch.setattr(daemon, "_reload", fails)
    devices.update(pid.id, enabled=False)
    with pytest.raises(OSError, match="The disk is full"):
        await daemon.reload(pid.id)
    # Nothing else would stop them
    assert daemon.status_of(pid.id) is None and first.id not in daemon._runners and pid.id not in daemon._lists


async def test_one_changed_or_deleted_while_it_hangs_releases_what_it_holds_once_it_returns(
    daemon, devices, valves, acts, load, told
):
    act = load(declared='"time_limit": 0.2,')
    daemon._stop_timeout = 0.1
    pid = function(devices)
    slow, gone = action(devices, pid, "Slow"), action(devices, pid, "Gone")
    go = threading.Event()
    act.does["Slow"] = act.does["Gone"] = lambda self, values: go.wait(10)
    await daemon.start()
    await running(daemon, pid)
    for one in (slow, gone):
        with pytest.raises(ModuleError, match="didn't finish in 0.2 seconds"):
            await daemon.run_action(one.id)
    devices.update(slow.id, options={"seconds": 3})
    await daemon.reload(slow.id)
    devices.delete(gone.id)
    await daemon.reload(gone.id)
    # Two of it at once would be at the same hardware: it's said, and it isn't run
    status = daemon.status_of(slow.id)
    assert status.state == "error" and "still hasn't returned" in status.message
    with pytest.raises(LookupError, match="still hasn't returned"):
        await daemon.run_action(slow.id)
    assert act.teardowns == [] and set(daemon._stuck) == {slow.id, gone.id}
    go.set()
    await eventually(lambda: not any(runner.stuck for runner in daemon._stuck.values()))
    await daemon.check_for_changes()
    assert sorted(act.teardowns) == ["Gone", "Slow"] and daemon._stuck == {}
    assert daemon.status_of(slow.id).state == "running" and daemon.status_of(gone.id) is None
    act.does["Slow"] = lambda self, values: "fine"
    assert await daemon.run_action(slow.id) == "fine"
