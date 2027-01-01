# The fixtures of the other files are used by name
# ruff: noqa: F811
"""The methods that devices follow: their places, when they're asked, and what's done when one is changed."""

import asyncio
import dataclasses
import threading
import time as real
from datetime import UTC, datetime, timedelta

import pytest

from mycodo import methods as calc
from mycodo.daemon import methods as part
from mycodo.daemon.clock import Clock
from mycodo.daemon.context import RunState, SavedState
from mycodo.daemon.daemon import Daemon
from mycodo.daemon.methods import DeviceMethods, Methods
from mycodo.db import DeviceState
from mycodo.measurements import Point
from mycodo.methods import Is
from mycodo.module import ModuleError
from mycodo.registry import InvalidOptions
from mycodo.registry.options import Chosen
from mycodo.services import MethodService
from mycodo.services.devices import METHOD_KEY

from ..helpers import eventually
from .test_functions import system  # noqa: F401

pytestmark = pytest.mark.anyio

# Follows a method, and keeps what it was told
FOLLOWS = """
from mycodo.module import Function

MODULE = {
    "kind": "function", "id": "follows", "name": "Follows", "period": None, "clock": "wait",
    "options": [
        {"id": "by", "type": "select", "label": "By", "choices": ["method", "number"], "default": "method",
         "live": True},
        {"id": "method", "type": "method", "label": "Method", "live": True,
         "show_if": {"option": "by", "equals": "method"}},
        {"id": "second", "type": "method", "label": "Second", "live": True},
        {"id": "zones", "type": "group_list", "label": "Zones", "live": True, "options": [
            {"id": "method", "type": "method", "label": "Method"},
        ]},
        {"id": "wait", "type": "boolean", "label": "Wait until the clock is right", "default": True},
    ],
}


class Follows(Function):
    answers = []
    does = None

    def run(self):
        answer = self.method(self.options.method)
        if Follows.does is not None:
            Follows.does(self)
        Follows.answers.append(answer)
"""
BEGAN = datetime(2026, 3, 1, 12, tzinfo=UTC)


class Time:
    """The time for the methods, set by the test."""

    def __init__(self):
        self.now = BEGAN

    def on(self, **more):
        self.now += timedelta(**more)


@pytest.fixture
def follows(registry, write_module):
    return registry.add_file(write_module(FOLLOWS, "follows.py"), "builtin").cls


@pytest.fixture
def service(database, registry):
    return MethodService(database, registry)


@pytest.fixture
def clock(daemon, monkeypatch):
    time = Time()
    monkeypatch.setattr(daemon.methods, "now", lambda *_: time.now)
    return time


@pytest.fixture
def day(service):
    """20 from 08:00, 15 from 20:00."""
    made = service.add("schedule", "Day and night", {"kind": "temperature"})
    return service.set_rows(made.id, [{"time": "08:00:00", "value": 20}, {"time": "20:00:00", "value": 15}])


@pytest.fixture
def mash(service):
    """An hour at 50, a line from 50 to 70 in an hour, and an hour at 70."""
    made = service.add("program", "Mash", {"kind": "temperature"})
    return service.set_rows(
        made.id,
        [
            {"name": "Dough in", "length": 3600, "value": 50},
            {"name": "Heat", "length": 3600, "value": 50, "does": "line"},
            {"name": "Rest", "length": 3600, "value": 70},
        ],
    )


def add(devices, enabled=True, **options):
    device = devices.add("function", "follows", name="Follower", options=options)
    return devices.update(device.id, enabled=enabled)


def by(method):
    return {"method": method.id}


def saved(database, device):
    with database.read() as session:
        rows = session.query(DeviceState).filter_by(device_id=device.id)
        return {row.key.removeprefix(METHOD_KEY): row.value for row in rows if row.key.startswith(METHOD_KEY)}


async def again(daemon, device, follows):
    """Have it run once more, and return what it was told."""
    before = len(follows.answers)
    daemon._runners[device.id].look_again()
    await eventually(lambda: len(follows.answers) > before)
    return follows.answers[-1]


async def told(follows, times=1):
    await eventually(lambda: len(follows.answers) >= times)
    return follows.answers[-1]


# What a method gives


async def test_a_schedule_is_read_by_the_time_of_day(daemon, devices, follows, clock, day):
    device = add(devices, method=by(day))
    await daemon.start()
    answer = await told(follows)
    assert (answer.what, answer.value) == (Is.VALUE, 20.0)
    assert answer.next_change == BEGAN + timedelta(hours=8)
    clock.on(hours=9)
    assert (await again(daemon, device, follows)).value == 15.0


async def test_a_program_begins_when_its_activated_and_goes_on_at_its_place(
    daemon, devices, database, registry, store, follows, clock, mash, tmp_path
):
    device = add(devices, method=by(mash))
    await daemon.start()
    answer = await told(follows)
    assert (answer.value, answer.stands.number, answer.stands.of) == (50.0, 1, 3)
    await eventually(lambda: saved(database, device).get("method", {}).get("record"))
    clock.on(minutes=90)
    answer = await again(daemon, device, follows)
    assert (answer.value, answer.moving, answer.stands.name) == (60.0, True, "Heat")
    await eventually(lambda: saved(database, device)["method"]["record"]["number"] == 1)
    # What's kept counts after a restart, and so does the time in between
    await daemon.stop()
    clock.on(minutes=45)
    later = Daemon(database, registry, store, pending_file=tmp_path / "other.jsonl", write_interval=0.02)
    later.methods.now = lambda *_: clock.now
    follows.answers.clear()
    await later.start()
    try:
        answer = await told(follows)
        assert (answer.value, answer.stands.number) == (70.0, 3)
        clock.on(hours=1)
        assert (await again(later, device, follows)).what is Is.FINISHED
    finally:
        await later.stop()


async def test_it_begins_anew_when_its_activated_again(daemon, devices, database, follows, clock, mash):
    device = add(devices, method=by(mash))
    await daemon.start()
    await told(follows)
    clock.on(minutes=130)
    assert (await again(daemon, device, follows)).value == 70.0
    devices.update(device.id, enabled=False)
    await daemon.reload(device.id)
    assert saved(database, device) == {}
    follows.answers.clear()
    devices.update(device.id, enabled=True)
    await daemon.reload(device.id)
    assert (await told(follows)).value == 50.0


async def test_one_that_cant_be_read_says_why_and_the_device_runs(daemon, devices, database, follows, clock, service):
    empty = service.add("schedule", "Empty")
    device = add(devices, method=by(empty))
    await daemon.start()
    answer = await told(follows)
    assert answer.what is Is.NO_VALUE and answer.why
    await eventually(lambda: daemon.status_of(device.id).state == "running")
    follows.does = lambda self: follows.answers.append(self.method(None))
    await again(daemon, device, follows)
    assert follows.answers[-2].why == part.NOT_PICKED
    follows.does = lambda self: follows.answers.append(self.method("nothing"))
    await again(daemon, device, follows)
    assert follows.answers[-2].why == part.NOT_IN_USE


async def test_the_same_method_in_two_options_is_asked_by_the_options_name(daemon, devices, follows, clock, mash):
    device = add(devices, method=by(mash), zones=[{"method": by(mash)}])
    await daemon.start()
    await told(follows)
    clock.on(minutes=130)
    item = devices.get(device.id).options["zones"][0]["id"]
    daemon._runners[device.id].start_over("zones")
    follows.does = lambda self: follows.answers.append(self.method(f"zones.{item}.method"))
    answer = await again(daemon, device, follows)
    assert (answer.value, follows.answers[-2].value) == (70.0, 50.0)


# When it's asked


async def test_its_run_when_the_value_changes_and_along_a_line(
    daemon, devices, follows, clock, service, mash, monkeypatch
):
    device = add(devices, method=by(mash))
    await daemon.start()
    await told(follows)
    runner = daemon._runners[device.id]
    place = runner._context.methods
    assert place.due_in() == pytest.approx(3600, abs=1)
    clock.on(minutes=30)
    assert place.due_in() == pytest.approx(1800, abs=1)
    clock.on(minutes=40)
    # Its time has come: nobody asked for this run but the method
    assert place.due_in() < 0
    before = len(follows.answers)
    runner._wake.set()
    await eventually(lambda: len(follows.answers) == before + 1)
    assert follows.answers[-1].moving and place.due_in() == pytest.approx(part.FOLLOWS_EVERY, abs=1)
    # With a period it's run often enough
    devices.update(device.id, period=60)
    await daemon.reload(device.id)
    await eventually(lambda: (place.due_in() or 0) > 60)


async def test_a_run_that_doesnt_ask_isnt_run_again_for_it(daemon, devices, follows, clock, day):
    device = add(devices, method=by(day))
    await daemon.start()
    await told(follows)
    place = daemon._runners[device.id]._context.methods
    assert place.due_in() is not None
    place.begin_run()
    assert place.due_in() is None


async def test_one_that_was_off_for_long_is_walked_on_in_parts(daemon, devices, follows, clock, service, monkeypatch):
    monkeypatch.setattr(part, "STEPS_AT_ONCE", 5)
    # At once: the clock of the test stands still
    monkeypatch.setattr(part, "WALK_ON_AFTER", -1.0)
    made = service.add("program", "Long")
    service.set_rows(made.id, [{"length": 60, "value": number} for number in range(20)])
    device = add(devices, method=by(made))
    await daemon.start()
    await told(follows)
    clock.on(minutes=12, seconds=30)
    await again(daemon, device, follows)
    await eventually(lambda: follows.answers[-1].value == 12.0)
    assert "off for so long" in follows.answers[-2].why


# Another method, or a changed one


async def test_another_method_begins_when_its_picked(daemon, devices, database, follows, clock, service, mash):
    other = service.copy(mash.id, "Other mash")
    device = add(devices, method=by(mash))
    await daemon.start()
    await told(follows)
    runner = daemon._runners[device.id]
    clock.on(minutes=130)
    assert (await again(daemon, device, follows)).value == 70.0
    devices.update(device.id, options={"method": by(other)})
    await daemon.reload(device.id)
    await eventually(lambda: follows.answers[-1].value == 50.0)
    # It wasn't started again for that
    assert daemon._runners[device.id] is runner
    await eventually(lambda: saved(database, device)["method"]["method"] == other.id)
    # Nothing is kept of one that isn't picked any more
    devices.update(device.id, options={"method": None})
    await daemon.reload(device.id)
    await eventually(lambda: follows.answers[-1].why == part.NOT_PICKED)
    await eventually(lambda: saved(database, device) == {})


async def test_a_setting_that_isnt_the_method_leaves_it_where_it_is(daemon, devices, follows, clock, mash, day):
    device = add(devices, method=by(mash))
    await daemon.start()
    await told(follows)
    clock.on(minutes=130)
    before = len(follows.answers)
    devices.update(device.id, options={"method": by(mash), "second": by(day)})
    await daemon.reload(device.id)
    await told(follows, before + 1)
    assert follows.answers[-1].value == 70.0
    # Also when it's started again
    devices.update(device.id, options={"method": by(mash), "wait": False})
    await daemon.reload(device.id)
    await told(follows, before + 2)
    assert follows.answers[-1].value == 70.0


async def test_a_changed_program_stays_in_its_step(daemon, devices, follows, clock, service, mash):
    add(devices, method=by(mash))
    await daemon.start()
    await told(follows)
    clock.on(minutes=50)
    # Made shorter than the time in it: over at the change, not at some moment before it
    rows = [row.id for row in mash.rows]
    service.change_row(mash.id, rows[0], {"length": 1800})
    await daemon.method_changed(mash.id)
    answer = await told(follows, 2)
    assert (answer.stands.number, answer.value) == (2, 50.0)
    assert answer.stands.ends == clock.now + timedelta(hours=1)
    # One before it: the place goes by the step
    clock.on(minutes=30)
    service.add_row(mash.id, {"name": "New", "length": 60, "value": 1}, after=None)
    await daemon.method_changed(mash.id)
    # It may have been run once more before that, for the time that went by
    await eventually(lambda: follows.answers[-1].stands.number == 3)
    answer = follows.answers[-1]
    assert (answer.stands.name, answer.value) == ("Heat", 60.0)
    # Taken out: the one that's at its number now begins
    service.delete_row(mash.id, rows[1])
    await daemon.method_changed(mash.id)
    await eventually(lambda: follows.answers[-1].stands.name == "Rest")
    assert follows.answers[-1].stands.ends == clock.now + timedelta(hours=1)


async def test_a_change_runs_what_holds_it_all_the_way_up(daemon, devices, follows, clock, service, day):
    grow = service.add("program", "Grow", {"kind": "temperature"})
    service.add_row(grow.id, {"length": 86400, "does": "follow", "schedule": day.id})
    device = add(devices, method=by(grow))
    await daemon.start()
    assert (await told(follows)).value == 20.0
    service.change_row(day.id, day.rows[0].id, {"value": 23})
    await daemon.method_changed(day.id)
    assert (await told(follows, 2)).value == 23.0
    # One that has nothing to do with it runs nothing
    other = service.add("schedule", "Other")
    await daemon.method_changed(other.id)
    await daemon.method_changed(day.id)
    await asyncio.sleep(0.1)
    assert len(follows.answers) == 2
    # And a change the daemon wasn't told of is found
    service.change_row(day.id, day.rows[0].id, {"value": 24})
    await daemon.check_for_changes()
    assert (await told(follows, 3)).value == 24.0
    # Without a change the methods aren't read again
    pick, reads = daemon.methods.pick, []
    daemon.methods.pick = lambda wanted: reads.append(wanted) or pick(wanted)
    await daemon.check_for_changes()
    assert reads == []
    service.delete_row(day.id, day.rows[1].id)
    await daemon.check_for_changes()
    assert len(reads) == 1
    assert daemon.status_of(device.id).state == "running"


async def test_a_method_changed_while_a_device_starts_isnt_missed(daemon, devices, follows, clock, service, day):
    device = add(devices, method=by(day), enabled=False)
    await daemon.start()
    pick, reads = daemon.methods.pick, []

    def slow(wanted):
        found = pick(wanted)
        if not reads:
            service.change_row(day.id, day.rows[0].id, {"value": 23})
            daemon.methods.changes += 1
        reads.append(wanted)
        return found

    daemon.methods.pick = slow
    devices.update(device.id, enabled=True)
    await daemon.reload(device.id)
    assert (await told(follows)).value == 23.0
    assert len(reads) == 2


# The clock


@pytest.fixture
def unset(daemon, system):
    daemon.clock = system.clock()
    return daemon


async def test_what_goes_by_the_time_of_day_waits_and_a_new_start_doesnt(
    unset, devices, follows, clock, service, day, mash
):
    held = service.add("program", "Holds a day", {"kind": "temperature"})
    service.add_row(held.id, {"length": 60, "value": 1})
    service.add_row(held.id, {"length": 60, "does": "follow", "schedule": day.id})
    waits = [add(devices, method=by(one)) for one in (day, held)]
    runs = add(devices, method=by(mash))
    anyway = add(devices, method=by(day), wait=False)
    await unset.start()
    await told(follows, 2)
    assert all(unset.status_of(device.id).waits_for_clock for device in waits)
    assert not unset.status_of(runs.id).waits_for_clock and not unset.status_of(anyway.id).waits_for_clock
    # Picking one that begins now ends the waiting
    devices.update(waits[0].id, options={"method": by(mash)})
    await unset.reload(waits[0].id)
    await eventually(lambda: not unset.status_of(waits[0].id).waits_for_clock)
    await unset.clock_is_right()
    await eventually(lambda: not unset.status_of(waits[1].id).waits_for_clock)


async def test_a_program_from_before_this_start_waits(
    unset, devices, database, registry, store, follows, clock, mash, system, tmp_path
):
    device = add(devices, method=by(mash))
    await unset.start()
    await told(follows)
    # Saved in a thread of its own, once it was told
    await eventually(lambda: "method" in saved(database, device))
    assert saved(database, device)["method"]["clock_right"] is False
    # Started again with other settings, by the same daemon: it's no restart
    devices.update(device.id, log_level="debug")
    await unset.reload(device.id)
    assert not unset.status_of(device.id).waits_for_clock
    await unset.stop()
    follows.answers.clear()
    later = Daemon(database, registry, store, pending_file=tmp_path / "other.jsonl", write_interval=0.02)
    later.clock, later.methods.now = system.clock(), lambda *_: clock.now
    await later.start()
    try:
        await eventually(lambda: later.status_of(device.id).waits_for_clock)
        assert follows.answers == []
        await later.clock_is_right()
        await told(follows)
        await eventually(lambda: saved(database, device)["method"]["clock_right"] is True)
    finally:
        await later.stop()


@pytest.fixture
def jumps(monkeypatch):
    """The system's clock, which the test sets."""

    class Clock:
        ahead = 0.0
        monotonic = staticmethod(real.monotonic)

        @classmethod
        def time(cls):
            return real.time() + cls.ahead

    monkeypatch.setattr("mycodo.daemon.daemon._LAG_INTERVAL", 0.02)
    monkeypatch.setattr("mycodo.daemon.daemon.time", Clock)
    monkeypatch.setattr("mycodo.daemon.methods.time", Clock)
    return Clock


async def test_a_clock_thats_set_leaves_a_running_program_where_it_is(
    daemon, devices, database, follows, service, mash, jumps
):
    daemon.clock = Clock(linux=False)
    device = add(devices, method=by(mash))
    off = add(devices, method=by(mash), enabled=False)
    began = datetime.now(UTC) - timedelta(minutes=30)
    with database.write() as session:
        # A device that's active and isn't running now
        value = {"method": mash.id, "start": began.isoformat(), "clock_right": True, "by": "before"}
        session.add(DeviceState(device_id=off.id, key=f"{METHOD_KEY}method", value=value))
    await daemon.start()
    ends = (await told(follows)).stands.ends
    jumps.ahead = 3 * 86400.0
    await eventually(lambda: len(follows.answers) > 1)
    answer = follows.answers[-1]
    assert answer.stands.number == 1
    assert answer.stands.ends - ends == pytest.approx(timedelta(days=3), abs=timedelta(seconds=1))
    await eventually(
        lambda: datetime.fromisoformat(saved(database, off)["method"]["start"]) - began > timedelta(days=2)
    )
    assert daemon.status_of(device.id).state == "running"


def test_until_the_daemon_has_seen_a_jump_the_time_is_as_before(database, jumps):
    methods = Methods(database)
    before = methods.now()
    jumps.ahead = 3 * 86400.0
    assert methods.now() - before < timedelta(seconds=5)
    methods.clock_was_set(jumps.ahead, True)
    assert methods.now() - before > timedelta(days=2)


@pytest.mark.parametrize(
    ("written_right", "was_right", "moves"), [(True, True, True), (False, False, True), (True, False, False)]
)
def test_what_is_moved_when_the_clock_is_set(written_right, was_right, moves):
    """A place that was written by a right clock stays when a wrong one is put right: a Pi without a clock of its
    own starts at the time it was switched off, and the time it was off for counts."""
    record = calc.begin(BEGAN, clock_right=written_right)
    kept = {"method": "m", "start": BEGAN.isoformat(), "clock_right": written_right, "record": record.plain()}
    found = part._moved(kept, 3600.0, was_right, True)
    after = BEGAN + timedelta(hours=1) if moves else BEGAN
    assert datetime.fromisoformat(found["start"]) == after
    assert datetime.fromisoformat(found["record"]["began"]) == after
    assert found["clock_right"] is True and found["record"]["clock_right"] is True
    assert kept["start"] == BEGAN.isoformat()


def test_a_date_thats_set_isnt_moved_and_the_rest_of_the_record_is():
    record = dataclasses.replace(
        calc.begin(BEGAN, now=False), entered=BEGAN, counting_since=BEGAN, frozen_since=BEGAN, finished=None
    )
    found = calc.moved(record, 60)
    assert (found.began, found.finished) == (BEGAN, None)
    assert {found.entered, found.counting_since, found.frozen_since} == {BEGAN + timedelta(minutes=1)}


# What's kept


def test_a_module_neither_sees_nor_writes_its_place(database, devices, follows):
    device = add(devices, enabled=False)
    state = SavedState(database, device.id)
    run_state = RunState(state)
    state[f"{METHOD_KEY}method"] = {"method": "m"}
    run_state["step"] = 2
    assert dict(run_state) == {"step": 2} and len(run_state) == 1
    assert "method:method" not in run_state
    with pytest.raises(ModuleError, match="those are Mycodo's"):
        run_state["method:method"] = {}
    with pytest.raises(KeyError):
        del run_state["method:method"]
    run_state.clear()
    assert dict(state) == {f"{METHOD_KEY}method": {"method": "m"}}


async def test_what_still_runs_of_a_deactivated_one_brings_no_place_back(
    daemon, devices, database, follows, clock, mash
):
    inside, go, answers = threading.Event(), threading.Event(), []

    def does(self):
        inside.set()
        go.wait(10)
        answers.append(self.method(self.options.method))

    device = add(devices, method=by(mash))
    follows.does = does
    await daemon.start()
    await eventually(inside.is_set)
    clock.on(minutes=130)
    devices.update(device.id, enabled=False)
    stopping = asyncio.create_task(daemon.reload(device.id))
    await asyncio.sleep(0.1)
    go.set()
    await stopping
    assert len(answers) == 1
    assert saved(database, device) == {}


def test_many_ask_at_the_same_time(database, devices, follows, service, mash):
    """A module's thread, a process's questions and the loop: one walks the place at a time."""
    device = add(devices, enabled=False)
    methods, time = Methods(database, service), Time()
    methods.now = lambda *_: time.now
    state = SavedState(database, device.id)
    its = DeviceMethods(methods, state, part.logger, lambda: None)
    its.use(methods.pick({device.id: {"method": Chosen(mash.id)}})[device.id])
    time.on(minutes=90)
    found, wrong = [], []

    def ask():
        try:
            for _ in range(20):
                found.append(its.answer("method").value)
        except Exception as error:
            wrong.append(error)

    threads = [threading.Thread(target=ask) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert wrong == [] and set(found) == {60.0} and len(found) == 160
    assert its.option_of(mash.id) == "method" and its.start_over() and its.answer(mash.id).value == 50.0


# Setpoint tracking

TRACKS = """
from mycodo.module import Function, tracking

MODULE = {
    "kind": "function", "id": "tracks", "name": "Tracks", "period": None, "on_change": True,
    "clock": "setpoint_wait_for_clock",
    "options": [
        {"id": "measurement", "type": "measurement", "label": "Measurement", "required": True},
        *tracking.options("setpoint", of="measurement"),
    ],
}


class Tracks(Function):
    answers = []

    def run(self):
        Tracks.answers.append(self.tracked("setpoint"))
"""


@pytest.fixture
def tracks(registry, write_module):
    return registry.add_file(write_module(TRACKS, "tracks.py"), "builtin").cls


@pytest.fixture
def probe(devices):
    """Its temperature is stored in celsius, its humidity in percent."""
    return devices.add("input", "probe", name="Tent")


def temperature(device):
    return {"measurement": device.measurements[0].id}


def humidity(device):
    return {"measurement": device.measurements[1].id}


async def test_a_setpoint_is_a_number_a_method_or_a_measurement(
    daemon, devices, tracks, clock, day, probe, store, service
):
    other = devices.add("input", "probe", name="Outside")
    device = devices.add("function", "tracks", options={"measurement": temperature(probe), "setpoint": 21})
    devices.update(device.id, enabled=True)
    await daemon.start()
    await eventually(lambda: tracks.answers)
    assert (tracks.answers[-1].what, tracks.answers[-1].value) == (Is.VALUE, 21.0)

    async def with_options(**options):
        before = len(tracks.answers)
        devices.update(device.id, options={"measurement": temperature(probe), **options})
        await daemon.reload(device.id)
        await eventually(lambda: len(tracks.answers) > before)
        return tracks.answers[-1]

    answer = await with_options(setpoint_source="schedule", setpoint_method=by(day))
    assert (answer.value, answer.next_change) == (20.0, BEGAN + timedelta(hours=8))
    follows = {"setpoint_source": "measurement", "setpoint_measurement": temperature(other), "setpoint_offset": -2}
    assert (await with_options(**follows)).what is Is.NO_VALUE
    # A new value of what it follows runs it
    before = len(tracks.answers)
    daemon.writer.add(Point(other.measurements[0].id, datetime.now(UTC), 25.0))
    daemon._publish_points(other.id, [Point(other.measurements[0].id, datetime.now(UTC), 25.0)])
    await eventually(lambda: len(tracks.answers) > before)
    assert tracks.answers[-1].value == 23.0
    assert daemon._runners[device.id].device.options["setpoint_source"] == "measurement"


async def test_what_a_method_gives_is_converted_to_what_its_for(daemon, devices, tracks, clock, service, probe, day):
    """A concentration is stored in ppm, and the probe's humidity in percent."""
    made = service.add("schedule", "CO2", {"kind": "co2"})
    service.add_row(made.id, {"value": 5000})
    device = devices.add(
        "function",
        "tracks",
        options={"measurement": humidity(probe), "setpoint_source": "schedule", "setpoint_method": by(made)},
    )
    devices.update(device.id, enabled=True)
    await daemon.start()
    await eventually(lambda: tracks.answers)
    assert (tracks.answers[-1].value, tracks.answers[-1].own) == (0.5, None)


async def test_what_isnt_a_setpoint_is_refused_as_it_is_saved(devices, tracks, service, probe, day, database):
    def refused(option, says, **options):
        with pytest.raises(InvalidOptions) as error:
            devices.add("function", "tracks", options={"measurement": temperature(probe), **options})
        assert list(error.value.errors) == [option] and says in error.value.errors[option]

    method = {"setpoint_source": "schedule"}
    lights = service.add("schedule", "Lights", {"on_off": True})
    shift = service.add("schedule", "Shift", {"kind": "temperature", "difference": True})
    wet = service.add("schedule", "Wet", {"kind": "humidity"})
    plain = service.add("schedule", "Plain")
    refused("setpoint_method", "gives on and off", **method, setpoint_method=by(lights))
    refused("setpoint_method", "gives differences", **method, setpoint_method=by(shift))
    refused("setpoint_method", "can't be converted to Temperature", **method, setpoint_method=by(wet))
    refused(
        "setpoint_measurement",
        "This measurement is of the kind",
        setpoint_source="measurement",
        setpoint_measurement=humidity(probe),
    )
    devices.add(
        "function", "tracks", options={"measurement": temperature(probe), **method, "setpoint_method": by(plain)}
    )
    # One that isn't in use, or without a measurement yet, has nothing to fit
    devices.add("function", "tracks", options={"measurement": temperature(probe), "setpoint_method": by(wet)})
    device = devices.add("function", "tracks", options={**method, "setpoint_method": by(wet)})
    # And another measurement chosen later is looked at too
    with pytest.raises(InvalidOptions, match="can't be converted"):
        devices.update(device.id, options={**method, "setpoint_method": by(wet), "measurement": temperature(probe)})


async def test_a_method_of_another_type_is_refused(registry, devices, service, write_module, day, mash):
    only = """
from mycodo.module import Function
MODULE = {
    "kind": "function", "id": "runs_one", "name": "Runs one",
    "options": [{"id": "program", "type": "method", "label": "Program", "kinds": ["program"]}],
}
class RunsOne(Function):
    def run(self): pass
"""
    registry.add_file(write_module(only, "runs_one.py"), "builtin")
    devices.add("function", "runs_one", options={"program": by(mash)})
    with pytest.raises(InvalidOptions, match="takes a program"):
        devices.add("function", "runs_one", options={"program": by(day)})


# Start over


async def test_start_over(daemon, devices, database, follows, clock, mash):
    device = add(devices, method=by(mash))
    await daemon.start()
    await told(follows)
    clock.on(minutes=130)
    assert (await again(daemon, device, follows)).value == 70.0
    with pytest.raises(InvalidOptions):
        # It has more than one option for a method, and says which is meant
        await daemon.command(device.id, "start_over", {})
    before = len(follows.answers)
    said = await daemon.command(device.id, "start_over", {"method": "method"}, by="the user kyle")
    assert said == "It begins again from its start"
    await told(follows, before + 1)
    assert follows.answers[-1].value == 50.0
    await eventually(lambda: datetime.fromisoformat(saved(database, device)["method"]["start"]) == clock.now)
    with pytest.raises(ModuleError, match="no method"):
        await daemon.command(device.id, "start_over", {"method": "second"})


async def test_a_clock_put_right_doesnt_lose_the_time_mycodo_was_off(
    unset, devices, database, follows, mash, jumps, system
):
    """A Pi that was off for an hour starts at the time it was switched off, until a time server is asked."""
    device = add(devices, method=by(mash))
    began = datetime.now(UTC) - timedelta(minutes=30)
    with database.write() as session:
        value = {"method": mash.id, "start": began.isoformat(), "clock_right": True, "by": "before"}
        session.add(DeviceState(device_id=device.id, key=f"{METHOD_KEY}method", value=value))
    await unset.start()
    await eventually(lambda: unset.status_of(device.id).waits_for_clock)
    system.kernel, jumps.ahead = True, 3600.0
    answer = await told(follows)
    # Half an hour before it went off and the hour since
    assert answer.stands.number == 2 and answer.value == pytest.approx(60, abs=0.5)


@pytest.fixture
def off_since(database, mash):
    """Say that a device began with the mash half an hour before the system was switched off."""

    def off_since(device):
        began = datetime.now(UTC) - timedelta(minutes=30)
        with database.write() as session:
            value = {"method": mash.id, "start": began.isoformat(), "clock_right": True, "by": "before"}
            session.add(DeviceState(device_id=device.id, key=f"{METHOD_KEY}method", value=value))

    return off_since


async def test_the_time_is_said_to_be_right_before_the_jump_was_seen(unset, devices, follows, mash, jumps, off_since):
    device = add(devices, method=by(mash))
    off_since(device)
    await unset.start()
    await eventually(lambda: unset.status_of(device.id).waits_for_clock)
    # Set by hand, and the button pressed at once
    jumps.ahead = 3600.0
    await unset.clock_is_right()
    await told(follows)
    await asyncio.sleep(0.1)
    answer = await again(unset, device, follows)
    assert answer.stands.number == 2 and answer.value == pytest.approx(60, abs=0.5)


async def test_the_clock_is_set_while_the_system_is_asked_about_it(
    unset, devices, follows, mash, jumps, off_since, monkeypatch
):
    monkeypatch.setattr("mycodo.daemon.daemon.CLOCK_INTERVAL", 0.05)
    device = add(devices, method=by(mash))
    off_since(device)
    await unset.start()
    await eventually(lambda: unset.status_of(device.id).waits_for_clock)

    def synchronized():
        jumps.ahead = 3600.0
        return True

    unset.clock._synchronized = synchronized
    await told(follows)
    await asyncio.sleep(0.1)
    answer = await again(unset, device, follows)
    assert answer.stands.number == 2 and answer.value == pytest.approx(60, abs=0.5)


@pytest.mark.parametrize("seconds", [3 * 86400.0, -3 * 86400.0])
async def test_one_thats_asked_while_the_places_are_moved(daemon, devices, follows, mash, jumps, seconds):
    """A module's thread asks after the first devices were moved and before its own was."""
    daemon.clock = Clock(linux=False)
    device = add(devices, method=by(mash))
    await daemon.start()
    ends = (await told(follows)).stands.ends
    runner, between = daemon._runners[device.id], []
    move, place = runner.clock_was_moved, runner._context.methods

    def moved(*given):
        between.append(place.answer("method"))
        move(*given)
        between.append(place.answer("method"))

    runner.clock_was_moved = moved
    jumps.ahead = seconds
    await eventually(lambda: between)
    before, after = between
    assert (before.stands.number, after.stands.number) == (1, 1)
    assert before.stands.ends == ends
    assert after.stands.ends - ends == pytest.approx(timedelta(seconds=seconds), abs=timedelta(seconds=1))


async def test_a_program_keeps_its_place_while_a_number_is_used(daemon, devices, database, follows, clock, mash, day):
    device = add(devices, method=by(mash))
    await daemon.start()
    await told(follows)
    clock.on(minutes=30)
    devices.update(device.id, options={"by": "number", "method": by(mash)})
    await daemon.reload(device.id)
    await eventually(lambda: follows.answers[-1].why == part.NOT_IN_USE)
    # Time goes on meanwhile
    clock.on(minutes=100)
    devices.update(device.id, options={"by": "method", "method": by(mash)})
    await daemon.reload(device.id)
    await eventually(lambda: follows.answers[-1].what is Is.VALUE)
    assert (follows.answers[-1].stands.number, follows.answers[-1].value) == (3, 70.0)
    # It's another start once the option had another one, or none
    devices.update(device.id, options={"by": "number", "method": None})
    await daemon.reload(device.id)
    await eventually(lambda: saved(database, device) == {})


def test_one_that_was_closed_saves_no_place(database, devices, follows, service, mash):
    """A call that outlasts its device's stop, of whatever kind: the place is the next one's, or was emptied."""
    device = add(devices, enabled=False)
    methods, time = Methods(database, service), Time()
    methods.now = lambda *_: time.now
    its = DeviceMethods(methods, SavedState(database, device.id), part.logger, lambda: None)
    its.use(methods.pick({device.id: {"method": Chosen(mash.id)}})[device.id])
    its.answer("method")
    its.close()
    kept = saved(database, device)
    time.on(minutes=90)
    assert its.answer("method").value == 60.0
    its.clock_was_set(3600.0, True)
    assert its.start_over() and saved(database, device) == kept


ACTS = """
from mycodo.module import Action

MODULE = {
    "kind": "action", "id": "acts", "name": "Acts", "applies_to": ["function"],
    "options": [{"id": "method", "type": "method", "label": "Method"}],
}


class Acts(Action):
    def run(self, event):
        return str(self.method(self.options.method).value)
"""
HOLDS = """
from mycodo.module import Function

MODULE = {"kind": "function", "id": "holds", "name": "Holds", "period": None, "actions": True}


class Holds(Function):
    def run(self): pass
"""


async def test_the_actions_of_a_deactivated_function_begin_anew_with_it(
    daemon, devices, database, registry, write_module, clock, mash
):
    registry.add_file(write_module(ACTS, "acts.py"), "builtin")
    registry.add_file(write_module(HOLDS, "holds.py"), "builtin")
    assert registry.problems == {}
    parent = devices.add("function", "holds")
    action = devices.add("action", "acts", parent_id=parent.id, options={"method": by(mash)})
    devices.update(action.id, enabled=True)
    devices.update(parent.id, enabled=True)
    await daemon.start()
    assert await daemon.run_action(action.id) == "50.0"
    clock.on(minutes=130)
    assert await daemon.run_action(action.id) == "70.0"
    # The parent started again isn't the parent deactivated
    devices.update(parent.id, log_level="debug")
    await daemon.reload(parent.id)
    assert await daemon.run_action(action.id) == "70.0"
    devices.update(parent.id, enabled=False)
    assert saved(database, action) == {}
    await daemon.reload(parent.id)
    assert saved(database, action) == {}
    devices.update(parent.id, enabled=True)
    await daemon.reload(parent.id)
    assert await daemon.run_action(action.id) == "50.0"
    devices.update(action.id, enabled=False)
    await daemon.reload(action.id)
    assert saved(database, action) == {}


TWO = """
from mycodo.module import Function, tracking

MODULE = {
    "kind": "function", "id": "two", "name": "Two", "period": None, "clock": "wait",
    "options": [
        {"id": "measurement", "type": "measurement", "label": "Measurement", "required": True},
        {"id": "wait", "type": "boolean", "label": "Wait until the clock is right", "default": True},
        *tracking.options("day", of="measurement", label="Day", wait_for_clock=False),
        *tracking.options("night", of="measurement", label="Night", wait_for_clock=False),
    ],
}


class Two(Function):
    answers = []

    def run(self):
        Two.answers.append((self.tracked("day").value, self.tracked("night").value))
"""


async def test_two_tracked_values_wait_only_for_the_one_that_goes_by_the_clock(
    unset, devices, registry, write_module, probe, day, clock
):
    each = '"clock": ["day_wait_for_clock", "night_wait_for_clock"]'
    two = registry.add_file(
        write_module(TWO.replace('"clock": "wait"', each).replace(", wait_for_clock=False", ""), "two.py"), "builtin"
    ).cls
    assert registry.problems == {}
    night = {"night_source": "schedule", "night_method": by(day)}
    numbers, waits, anyway = (
        devices.add("function", "two", options={"measurement": temperature(probe), "day": 25} | options)
        for options in ({"night": 19}, night, night | {"night_wait_for_clock": False})
    )
    for device in (numbers, waits, anyway):
        devices.update(device.id, enabled=True)
    await unset.start()
    await eventually(lambda: sorted(two.answers) == [(25.0, 19.0), (25.0, 20.0)])
    await eventually(lambda: unset.status_of(waits.id).waits_for_clock)
    assert not any(unset.status_of(one.id).waits_for_clock for one in (numbers, anyway))


async def test_two_tracked_values_wait_with_one_option(unset, devices, registry, write_module, probe, day, clock):
    two = registry.add_file(write_module(TWO, "two.py"), "builtin").cls
    assert registry.problems == {}
    night = {"night_source": "schedule", "night_method": by(day)}
    waits, anyway = (
        devices.add("function", "two", options={"measurement": temperature(probe), "day": 25, "wait": wait, **night})
        for wait in (True, False)
    )
    for device in (waits, anyway):
        devices.update(device.id, enabled=True)
    await unset.start()
    await eventually(lambda: two.answers == [(25.0, 20.0)])
    await eventually(lambda: unset.status_of(waits.id).waits_for_clock)
    assert not unset.status_of(anyway.id).waits_for_clock
    await unset.clock_is_right()
    await eventually(lambda: not unset.status_of(waits.id).waits_for_clock)
