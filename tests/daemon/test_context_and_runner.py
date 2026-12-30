"""What a running module gets from the daemon, and how one Input is run."""

import asyncio
import dataclasses
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from mycodo.daemon.context import DeviceContext, SavedState, _stored_by
from mycodo.daemon.runner import ERROR, RUNNING, STOPPED, InputRunner, spread
from mycodo.db import Device, Measurement
from mycodo.measurements import MeasurementWriter, Point
from mycodo.module import ModuleError

from ..helpers import eventually

pytestmark = pytest.mark.anyio

DAY = timedelta(days=1)
LONG_AGO, FAR_AHEAD = datetime(2000, 1, 1, tzinfo=UTC), datetime(2100, 1, 1, tzinfo=UTC)


@pytest.fixture
def writer(store):
    return MeasurementWriter(store, interval=0.02)


@pytest.fixture
def make(database, registry, devices, store, writer):
    """Makes a device of a module and the runner that runs it. Every runner is stopped after the test."""
    runners = []

    def make(module_id="probe", options=None, changes=(), **arguments):
        device = devices.add("input", module_id, options=options or {})
        if changes:
            with database.write() as session:
                changes(session, session.get(Device, device.id))
        module = registry.get("input", module_id)
        stored = []
        context = DeviceContext(
            devices.get(device.id, secrets=True),
            module,
            database,
            writer,
            store,
            registry.units,
            asyncio.get_running_loop(),
            on_stored=lambda points, late: stored.extend(points),
        )
        runner = InputRunner(module, context, **arguments)
        runner.context, runner.cls, runner.stored = context, module.cls, stored
        runners.append(runner)
        return runner

    yield make
    for runner in runners:
        runner.cls.block = None
        runner.context.stop()
        runner._calls._thread.shutdown(wait=False)


async def values_of(store, writer, device, channel):
    await writer.flush()
    measurement = next(m for m in device.measurements if m.channel == channel)
    return [point.value for point in await store.range(measurement.id, LONG_AGO, FAR_AHEAD)]


async def test_values_are_stored_in_the_storage_unit_and_only_what_is_recorded(make, store, writer):
    runner = make(options={"offset": 0})
    time = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    # Channel 2 isn't recorded, channel 7 doesn't exist, and None means no value this time
    runner.context.store({0: 212.0, 1: 55, 2: 10.0, 7: 1.0}, time)
    runner.context.store({0: None, 1: 60.0}, time + timedelta(minutes=1))
    assert await values_of(store, writer, runner.device, 0) == [100.0]
    assert await values_of(store, writer, runner.device, 1) == [55.0, 60.0]
    assert await values_of(store, writer, runner.device, 2) == []
    assert [point.time for point in runner.stored[:2]] == [time, time]
    assert writer.latest(runner.device.measurements[0].id).value == 100.0


METERED = """
from mycodo.module import Output

MODULE = {
    "kind": "output", "id": "metered", "name": "Metered",
    "channels": [{"channel": 0, "type": "on_off", "name": "A"}, {"channel": 1, "type": "on_off", "name": "B"}],
    "measurements": [{"channel": 0, "kind": "power", "unit": "watt"}],
}


class Metered(Output):
    def set(self, channel, state=None, amount=None, duration=None):
        pass
"""


async def test_what_an_output_measures_isnt_taken_for_what_its_set_to(
    database, registry, devices, store, writer, write_module
):
    registry.add_file(write_module(METERED, "metered.py"))
    added = devices.add("output", "metered")
    context = DeviceContext(
        devices.get(added.id, secrets=True),
        registry.get("output", "metered"),
        database,
        writer,
        store,
        registry.units,
        asyncio.get_running_loop(),
    )
    # One it had on that channel once doesn't get what's of another kind now, also when that isn't recorded
    was = dataclasses.replace(added.measurements[0], id="was", kind="energy")
    now_off = dataclasses.replace(added.measurements[0], enabled=False)
    device = dataclasses.replace(added, measurements=[now_off, was])
    assert _stored_by(registry.get("output", "metered"), device) == {0: now_off}
    # The module has a measurement of its own on channel 0 only: on 1 there's nothing for it to store to
    context.store({0: 60.0, 1: 5.0})
    await writer.flush()
    recorded = {
        (one.channel, one.kind): [point.value for point in await store.range(one.id, LONG_AGO, FAR_AHEAD)]
        for one in added.measurements
    }
    assert recorded == {(0, "power"): [60.0], (0, "boolean"): [], (1, "boolean"): []}


async def test_a_value_that_isnt_a_number_is_left_out_and_the_rest_is_stored(make, store, writer, caplog):
    runner = make()
    time = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    runner.context.store({0: float("nan"), 1: 55.0}, time)
    runner.context.store({0: "warm", 1: float("inf")}, time + timedelta(minutes=1))
    assert await values_of(store, writer, runner.device, 0) == []
    assert await values_of(store, writer, runner.device, 1) == [55.0]
    assert "Channel 0: the value nan wasn't stored" in caplog.text
    assert "Channel 0: the value 'warm' wasn't stored" in caplog.text


async def test_a_measurements_own_scaling_or_equation_comes_before_the_unit(make, store, writer):
    def change(session, device):
        fahrenheit, humidity, _ = session.scalars(
            select(Measurement).where(Measurement.device_id == device.id).order_by(Measurement.position)
        ).all()
        reported = {"kind": "temperature", "unit": "fahrenheit"}
        fahrenheit.transform = {"type": "equation", "expression": "x + 18", "of": reported}
        reported = {"kind": "electrical_potential", "unit": "volt"}
        humidity.transform = {"type": "linear", "from": [0, 1023], "to": [0, 100], "invert": True, "of": reported}

    runner = make(changes=change)
    time = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    runner.context.store({0: 194.0, 1: 1023}, time)
    runner.context.store({0: -50, 1: 0}, time + timedelta(minutes=1))
    # 194 + 18 = 212 fahrenheit, stored as 100 celsius
    assert await values_of(store, writer, runner.device, 0) == pytest.approx([100.0, -35.5555], rel=1e-4)
    assert await values_of(store, writer, runner.device, 1) == pytest.approx([0.0, 100.0])


async def test_a_time_without_a_time_zone_is_the_modules_error_to_fix(make, writer, monkeypatch, caplog):
    context = make().context
    for wrong in (datetime(2026, 12, 1), 1796083200.0):
        # Said to the module where it calls store(), on the loop and in a thread
        with pytest.raises(ModuleError, match=r"needs a time zone: datetime.now\(UTC\)"):
            context.store({0: 70.0}, wrong)
        with pytest.raises(ModuleError, match="needs a time zone"):
            await asyncio.to_thread(context.store, {0: 70.0}, wrong)
    await asyncio.sleep(0.05)
    assert writer.pending == 0 and "Exception in callback" not in caplog.text
    context.store({0: 70.0}, datetime(2026, 12, 1, tzinfo=UTC))
    assert writer.pending == 1

    # Whatever else goes wrong after a thread's store() has returned is a line in the device's log
    def refuse(point, own_time=False):
        raise RuntimeError("the writer is closed")

    monkeypatch.setattr(writer, "add", refuse)
    await asyncio.to_thread(context.store, {0: 70.0})
    await eventually(lambda: "Probe: Values weren't stored: RuntimeError: the writer is closed" in caplog.text)


async def test_a_channels_options_are_checked_like_the_devices_own(make):
    from mycodo.db import Channel

    def saved(options):
        def change(session, device):
            first = select(Channel).where(Channel.device_id == device.id, Channel.number == 0)
            session.scalars(first).one().options = options

        return change

    assert make().context.channels[0].options.gain == 1
    # What the module no longer declares isn't handed to it
    options = make(changes=saved({"gain": 4, "range": "wide"})).context.channels[0].options
    assert options.gain == 4 and not hasattr(options, "range")
    with pytest.raises(ModuleError, match="The saved options of channel 0 don't fit the module any more"):
        make(changes=saved({"gain": "high"}))


async def test_a_teardown_that_takes_too_long_isnt_started_over(make, monkeypatch, caplog):
    from mycodo.daemon import runner as runner_module

    monkeypatch.setattr(runner_module, "TEARDOWN_TIMEOUT", 0.1)
    runner = make()
    runner.cls.teardown_takes = 0.5
    assert await runner.measure_now()
    # Not stopped as far as starting it again goes: that would be a second one on the same hardware
    assert await runner.stop() is False
    assert runner.stuck and "teardown() failed: teardown() didn't finish in 0.1 seconds" in caplog.text
    await eventually(lambda: not runner.stuck)
    assert await runner.finish() is True
    assert runner.cls.calls.count("teardown") == 1


async def test_storing_from_a_modules_thread_reaches_the_writer_on_the_loop(make, store, writer):
    runner = make()
    await asyncio.to_thread(runner.context.store, {1: 42.0})
    await eventually(lambda: len(runner.stored) == 1)
    assert await values_of(store, writer, runner.device, 1) == [42.0]


async def test_saved_state_survives_a_restart(make, database):
    runner = make()
    state = runner.context.state
    assert dict(state) == {}
    state["calibration"] = {"slope": 1.5, "points": [4, 7]}
    state["count"] = 1
    state["count"] += 1
    again = SavedState(database, runner.device.id)
    assert dict(again) == {"calibration": {"slope": 1.5, "points": [4, 7]}, "count": 2}
    del again["count"]
    with pytest.raises(KeyError):
        del again["count"]
    assert dict(SavedState(database, runner.device.id)) == {"calibration": {"slope": 1.5, "points": [4, 7]}}
    assert len(again) == 1 and "calibration" in again


async def test_saved_state_is_written_in_the_databases_thread(make, database, caplog):
    device = make().device
    held, go = threading.Event(), threading.Event()
    with ThreadPoolExecutor(max_workers=1) as worker:
        state = SavedState(database, device.id, worker)
        # As while another process writes: the thread is busy
        worker.submit(lambda: (held.set(), go.wait(10)))
        assert await asyncio.to_thread(held.wait, 10)
        started = time.monotonic()
        state["count"] = 1
        points = [4, 7]
        state["points"] = points
        # Not waited for on the loop, and what's changed after it was assigned isn't what's saved
        assert time.monotonic() - started < 0.5 and state["count"] == 1
        points.append(9)
        assert dict(SavedState(database, device.id)) == {}
        # A module's own thread waits for its write
        writing = asyncio.create_task(asyncio.to_thread(state.__setitem__, "count", 2))
        await asyncio.sleep(0.1)
        assert not writing.done()
        go.set()
        await writing
        assert dict(SavedState(database, device.id)) == {"count": 2, "points": [4, 7]}
        # What can't be saved is said where it's assigned, wherever that is
        with pytest.raises(TypeError):
            state["when"] = datetime.now(UTC)
        assert "when" not in state
        # And what goes wrong in the database, in the log on the loop, and to a module's thread

        @contextmanager
        def full():
            raise OSError("No space left on device")
            yield

        state._database = SimpleNamespace(write=full)
        state["count"] = 3
        await eventually(lambda: "Its state couldn't be saved: OSError: No space left on device" in caplog.text)
        with pytest.raises(OSError, match="No space left"):
            await asyncio.to_thread(state.__setitem__, "count", 4)


async def test_nothing_is_saved_for_a_device_that_was_deleted_meanwhile(make, database, devices):
    device = make().device
    state = SavedState(database, device.id)
    devices.delete(device.id)
    state["count"] = 1
    assert dict(SavedState(database, device.id)) == {}


async def test_other_devices_values_come_from_memory_and_from_the_store(make, store, writer):
    runner, other = make(), make()
    measurement_id = other.device.measurements[1].id
    now = datetime.now(UTC)
    assert runner.context.latest(measurement_id) is None
    for minutes, value in ((30, 50.0), (20, 52.0), (10, 54.0)):
        writer.add(Point(measurement_id, now - timedelta(minutes=minutes), value), own_time=True)
    await writer.flush()
    option = registry_option(measurement_id)
    assert runner.context.latest(option) == 54.0
    assert runner.context.latest(measurement_id, max_age=3600) == 54.0
    assert runner.context.latest(measurement_id, max_age=timedelta(minutes=5)) is None
    # Past values are asked of the store, from the module's thread
    history = await asyncio.to_thread(runner.context.history, option, now - timedelta(minutes=25))
    assert [value for _, value in history] == [52.0, 54.0]
    # Averaged in windows that start at the epoch, as InfluxDB's do: values at fixed times, so a window
    # can't start among them whenever the test runs (one did, just after midnight UTC)
    day = datetime(2026, 1, 1, tzinfo=UTC)
    for hours, value in ((1, 40.0), (2, 42.0), (3, 44.0)):
        writer.add(Point(measurement_id, day + timedelta(hours=hours), value))
    await writer.flush()
    averaged = await asyncio.to_thread(runner.context.history, measurement_id, day, day + DAY, timedelta(days=2))
    assert [value for _, value in averaged] == [42.0]
    with pytest.raises(ModuleError, match="plain def method"):
        runner.context.history(measurement_id, now - DAY)


def registry_option(measurement_id):
    from mycodo.registry.options import MeasurementRef

    return MeasurementRef(measurement=measurement_id)


async def test_sleep_returns_at_once_when_the_device_is_stopping(make):
    context = make().context
    assert context.stopping is False
    context.stop()
    started = asyncio.get_running_loop().time()
    await asyncio.to_thread(context.sleep, 30)
    assert context.stopping is True and asyncio.get_running_loop().time() - started < 5
    with pytest.raises(ModuleError, match="nothing to switch outputs with"):
        context.outputs.set("x", "on")


async def test_an_input_measures_every_period_and_its_values_are_stored(make, store, writer):
    runner = make(options={"offset": -180})
    changes = []
    runner._on_change = lambda device_id, status: changes.append((device_id, status.state))
    runner.start()
    await eventually(lambda: runner.cls.calls.count("measure") >= 3)
    assert runner.cls.calls[0] == "setup" and runner.cls.calls.count("setup") == 1
    assert (runner.status.state, runner.status.message, runner.status.errors) == (RUNNING, "", 0)
    assert runner.status.last_values == {0: 32.0, 1: 55.0, 2: 10.0}
    assert runner.status.last_measured_at is not None
    assert changes == [(runner.device.id, RUNNING)]
    await runner.stop()
    measured = runner.cls.calls.count("measure")
    assert runner.cls.calls[-1] == "teardown" and runner.status.state == STOPPED
    assert set(await values_of(store, writer, runner.device, 0)) == {0.0}
    assert runner.context.state["count"] == measured
    await asyncio.sleep(0.15)
    assert runner.cls.calls.count("measure") == measured


async def test_a_device_that_cant_start_says_why_and_is_tried_again(make):
    runner = make()
    runner.cls.fail_setup = True
    runner.start()
    await eventually(lambda: runner.status.errors >= 2)
    assert (runner.status.state, runner.status.message) == (ERROR, "No probe at 0x76")
    assert "measure" not in runner.cls.calls
    # The sensor is plugged in
    runner.cls.fail_setup = False
    await eventually(lambda: runner.status.state == RUNNING)
    assert runner.status.message == "" and runner.cls.calls.count("measure") >= 1
    await runner.stop()


async def test_a_measurement_that_fails_is_an_error_until_one_works(make, store, writer, caplog):
    runner = make()
    runner.cls.fail_measure = OSError("I2C bus error")
    runner.start()
    await eventually(lambda: runner.status.errors >= 2)
    assert runner.status.state == ERROR and runner.status.message.startswith("OSError: I2C bus error")
    runner.cls.fail_measure = ModuleError("The probe is dry")
    await eventually(lambda: runner.status.message.startswith("The probe is dry"))
    runner.cls.fail_measure = None
    await eventually(lambda: runner.status.state == RUNNING)
    errors = runner.status.errors
    await eventually(lambda: runner.cls.calls.count("measure") >= errors + 3)
    assert runner.status.errors == errors
    assert "Probe: OSError: I2C bus error" in caplog.text
    await runner.stop()
    assert len(await values_of(store, writer, runner.device, 1)) >= 2


def test_first_reads_are_spread():
    ids = [str(uuid.UUID(int=number * 7919)) for number in range(200)]
    waits = [spread(one, 15) for one in ids]
    # Always the same for a device, different between devices, over a quarter of the period
    assert waits == [spread(one, 15) for one in ids] and len(set(waits)) == 200
    assert 0 <= min(waits) < 0.2 and 3.5 < max(waits) < 3.75
    # And five seconds at most, whatever the period
    assert 4.5 < max(spread(one, 3600) for one in ids) < 5


async def test_a_start_offset_thats_set_is_taken_as_it_is(make, monkeypatch):
    from mycodo.daemon import runner as runner_module

    monkeypatch.setattr(runner_module, "spread", lambda device_id, period: 60.0)

    def at_once(session, device):
        device.start_offset = 0.0

    runner = make(changes=at_once)
    runner.start()
    await eventually(lambda: runner.status.state == RUNNING)
    await runner.stop()


async def test_a_sensor_that_keeps_failing_is_set_up_again_with_longer_waits(make, monkeypatch):
    from mycodo.daemon import runner as runner_module

    # The most it waits, for a period of 0.05 s: twice that
    monkeypatch.setattr(runner_module, "SET_UP_AGAIN_MOST", 0.1)
    runner = make()
    runner.cls.calls.clear()
    runner.cls.fail_measure = OSError("I2C bus error")
    said = []
    runner._on_change = lambda device_id, status: said.append(status.message)
    runner.start()
    await eventually(lambda: runner.cls.calls.count("teardown") >= 3)
    # Three failed reads, then its hardware is let go of and it's set up from the beginning
    assert runner.cls.calls[:10] == ["setup", *["measure"] * 3, "teardown"] * 2
    again = [message for message in said if "set up again" in message]
    assert again[0] == ("OSError: I2C bus error (failed 3 times in a row: it's set up again, next try in 1 s)")
    # Failing goes on for as long as it takes: the wait has a most, and grows without overflowing
    runner._starts_over = 100_000
    await eventually(lambda: runner._starts_over > 100_001)
    # It works: running, and three failures are needed again
    runner.cls.fail_measure = None
    await eventually(lambda: runner.status.state == RUNNING)
    assert runner._starts_over == runner._failed_reads == 0
    await runner.stop()


async def test_a_measurement_that_works_ends_a_long_wait(make):
    runner = make()
    runner.cls.fail_measure = OSError("unplugged")
    runner.start()
    await eventually(lambda: runner.status.errors >= 1)
    # As after many failures in a row: the next try is minutes away
    runner._starts_over = 20
    await eventually(lambda: "10 min" in runner.status.message)
    runner.cls.fail_measure = None
    # Plugged in again, and "Measure now": the reads go on from there
    await runner.measure_now()
    measured = runner.cls.calls.count("measure")
    await eventually(lambda: runner.cls.calls.count("measure") >= measured + 2)
    assert runner.status.state == RUNNING
    await runner.stop()


async def test_a_module_isnt_set_up_again_under_a_call_that_hangs(make):
    runner = make(measure_timeout=0.03)
    runner.cls.calls.clear()
    runner.cls.block = threading.Event()
    runner.start()
    await eventually(lambda: runner.status.errors >= 6)
    instance = runner._calls.instance
    assert instance is not None and runner.cls.calls == ["setup", "measure"]
    # It returned after all: the same module goes on
    runner.cls.block.set()
    runner.cls.block = None
    await eventually(lambda: runner.status.state == RUNNING)
    assert runner._calls.instance is instance
    await runner.stop()


@pytest.mark.parametrize("returns", [21.5, [21.5], "21.5"])
async def test_measure_has_to_return_values_by_channel(make, returns):
    runner = make()
    runner.cls.returns = returns
    with pytest.raises(ModuleError, match="returns values by channel"):
        await runner.measure_now()
    assert runner.status.state == ERROR
    runner.cls.returns = None


async def test_a_measurement_that_takes_too_long_doesnt_pile_up(make):
    runner = make(measure_timeout=0.05)
    runner.cls.block = threading.Event()
    messages = []
    runner._on_change = lambda device_id, status: messages.append(status.message)
    runner.start()
    # While it hangs, the next periods don't start another call behind it
    await eventually(lambda: runner.status.errors >= 3)
    assert messages[:2] == ["measure() didn't finish in 0.05 seconds", "The module is still busy with its last call"]
    assert runner.cls.calls.count("measure") == 1
    runner.cls.block.set()
    runner.cls.block = None
    await eventually(lambda: runner.status.state == RUNNING)
    await runner.stop()


async def test_a_module_can_be_async(make, store, writer):
    runner = make("async_probe")
    runner.start()
    await eventually(lambda: runner.cls.calls.count("measure") >= 2)
    assert runner.status.last_values == {0: 21.5}
    await runner.stop()
    assert runner.cls.calls[0] == "setup" and runner.cls.calls[-1] == "teardown"
    assert set(await values_of(store, writer, runner.device, 0)) == {21.5}
    # One that's too slow is stopped, which a thread can't be
    slow = make("async_probe", measure_timeout=0.05)
    slow.cls.delay = 5
    with pytest.raises(ModuleError, match="didn't finish in 0.05 seconds"):
        await slow.measure_now()
    slow.cls.delay = 0
    assert await slow.measure_now() == {0: 21.5}


async def test_measuring_now_returns_the_values_and_stores_them(make, store, writer):
    runner = make(options={"offset": 0})
    assert await runner.measure_now() == {0: 212.0, 1: 55.0, 2: 10.0}
    assert await values_of(store, writer, runner.device, 0) == [100.0]
    runner.cls.fail_measure = OSError("I2C bus error")
    with pytest.raises(OSError, match="I2C bus error"):
        await runner.measure_now()
    assert (runner.status.state, runner.status.errors) == (ERROR, 1)
    runner.cls.fail_measure = None
    await runner.stop()


async def test_a_listening_input_records_until_its_stopped(make, store, writer):
    runner = make("listener")
    runner.start()
    await eventually(lambda: len(runner.stored) >= 3)
    assert runner.status.state == RUNNING
    with pytest.raises(ModuleError, match="can't be asked to measure"):
        await runner.measure_now()
    await runner.stop()
    assert runner.cls.calls == ["setup", "listen", "teardown"]
    stored = len(runner.stored)
    await asyncio.sleep(0.1)
    assert len(runner.stored) == stored
    assert set(await values_of(store, writer, runner.device, 0)) == {20.0}


async def test_a_listening_input_that_gives_up_is_started_again(make):
    runner = make("listener", retry_interval=0.02)
    runner.cls.calls.clear()
    runner.cls.give_up = True
    runner.start()
    await eventually(lambda: runner.status.errors >= 2)
    assert runner.status.message == "listen() returned, though the device wasn't asked to stop"
    runner.cls.give_up = False
    await eventually(lambda: runner.status.state == RUNNING and len(runner.stored) >= 1)
    await runner.stop()


async def test_a_value_that_isnt_a_number_isnt_shown_as_the_newest_either(make):
    import json
    from decimal import Decimal

    runner = make()
    runner.cls.returns = {0: float("nan"), 1: 55, 2: float("inf"), 3: "warm", 4: None, 5: [21.5]}
    assert await runner.measure_now() == {1: 55.0}
    # What the status pages and the event stream send has to be valid JSON
    assert json.loads(json.dumps(runner.status.as_dict(), allow_nan=False))["last_values"] == {"1": 55.0}
    # What is stored is shown: a number in another form counts as one, as it does when it's stored
    runner.cls.returns = {0: Decimal("70.5"), 1: "55.5"}
    assert await runner.measure_now() == {0: 70.5, 1: 55.5}
    await runner.context._writer.flush()
    assert runner.context._writer.latest(runner.device.measurements[1].id).value == 55.5
    runner.cls.returns = None


async def test_stopping_an_async_module_returns_every_time(make):
    # On Python 3.11, asyncio.wait_for could swallow the cancellation when the call finished at
    # the same moment: the device went on measuring and stop() never returned
    for _ in range(25):
        runner = make("async_probe")
        runner.start()
        await eventually(lambda runner=runner: runner.cls.calls.count("measure") >= 1)
        await asyncio.wait_for(runner.stop(), 5)
        measured = runner.cls.calls.count("measure")
        await asyncio.sleep(0)
        assert runner.status.state == STOPPED and runner.cls.calls.count("measure") == measured


async def test_a_setup_that_takes_too_long_isnt_run_again_once_it_has_finished(make):
    runner = make(setup_timeout=0.1)
    runner.cls.setup_takes = 0.4
    messages = []
    runner._on_change = lambda device_id, status: messages.append(status.message)
    runner.start()
    await eventually(lambda: runner.status.state == RUNNING)
    runner.cls.setup_takes = 0
    assert messages[0] == "setup() didn't finish in 0.1 seconds"
    # It was the same setup that got ready, not a second one on the same hardware
    assert runner.cls.calls.count("setup") == 1
    await runner.stop()
    assert runner.cls.calls.count("teardown") == 1


async def test_one_stopped_in_the_moment_its_setup_finishes_is_torn_down(make):
    runner = make()
    runner.cls.calls.clear()
    runner.cls.setup_takes = 0.1
    runner.start()
    await eventually(lambda: runner._calls.running is not None)
    # Looked at each time around the loop: it has finished, and what waits for it hasn't gone on yet
    while not runner._calls.running.done():
        await asyncio.sleep(0)
    assert not runner._ready
    await runner.stop()
    assert runner.cls.calls == ["setup", "teardown"]


async def test_a_setup_that_took_too_long_and_then_failed_is_tried_again(make, caplog):
    runner = make(setup_timeout=0.05)
    runner.cls.setup_takes, runner.cls.fail_setup = 0.2, True
    runner.start()
    await eventually(lambda: runner.status.message == "No probe at 0x76" or runner.cls.calls.count("setup") >= 2)
    runner.cls.setup_takes, runner.cls.fail_setup = 0, False
    await eventually(lambda: runner.status.state == RUNNING)
    # Why it failed isn't lost, though nobody was waiting for it any more
    assert "Probe: setup() failed after its time was over: No probe at 0x76" in caplog.text
    await runner.stop()


async def test_a_listening_input_whose_setup_takes_too_long_isnt_set_up_again(make):
    runner = make("listener", setup_timeout=0.1, retry_interval=0.05)
    runner.cls.calls.clear()
    runner.cls.setup_takes = 0.4
    runner.start()
    await eventually(lambda: runner.status.state == ERROR)
    assert runner.status.message == "setup() didn't finish in 0.1 seconds"
    await eventually(lambda: runner.status.state == RUNNING and len(runner.stored) >= 1)
    # The same setup got ready: not a second one on the same hardware, and nothing torn down under it
    assert runner.cls.calls == ["setup", "listen"]
    await runner.stop()
    assert runner.cls.calls == ["setup", "listen", "teardown"]


async def test_a_measurement_that_was_asked_for_ends_when_the_device_is_stopped(make):
    runner = make("async_probe")
    runner.cls.calls.clear()
    runner.cls.delay = 0.5
    asked = asyncio.create_task(runner.measure_now())
    await eventually(lambda: "measure" in runner.cls.calls)
    assert await runner.stop() is True
    with pytest.raises(ModuleError, match="Async probe was stopped"):
        await asked
    # teardown() didn't run while measure() was still going
    assert runner.cls.calls == ["setup", "measure", "teardown"]
    assert runner.status.state == STOPPED and runner.status.errors == 0


async def test_a_device_stopped_during_its_setup_measures_nothing_and_is_torn_down(make):
    runner = make(stop_timeout=5)
    runner.cls.setup_takes = 0.3
    asked = asyncio.create_task(runner.measure_now())
    await eventually(lambda: "setup" in runner.cls.calls)
    # The stop waits for the setup() that is running, and nothing of the module is called after it
    assert await runner.stop() is True
    with pytest.raises(ModuleError, match="Probe was stopped"):
        await asked
    await asyncio.sleep(0.1)
    # What setup() opened is released, though the stop came before it was done
    assert runner.cls.calls == ["setup", "teardown"]
    # The same when it's the device's own start that is in setup()
    runner = make(stop_timeout=5)
    runner.cls.calls.clear()
    runner.start()
    await eventually(lambda: "setup" in runner.cls.calls)
    assert await runner.stop() is True
    assert runner.cls.calls == ["setup", "teardown"]


async def test_measure_now_that_waited_through_a_stop_doesnt_start_the_device_again(make):
    runner = make()
    assert await runner.measure_now()
    await runner._lock.acquire()  # as a measurement in progress holds it
    waiting = asyncio.create_task(runner.measure_now())
    await asyncio.sleep(0.05)
    stopping = asyncio.create_task(runner.stop())
    await asyncio.sleep(0.05)
    runner._lock.release()
    await stopping
    with pytest.raises(ModuleError, match="Probe was stopped"):
        await waiting
    assert runner.cls.calls == ["setup", "measure", "teardown"]
    assert runner.status.state == STOPPED
    runner.start()
    await asyncio.sleep(0.1)
    assert runner.cls.calls == ["setup", "measure", "teardown"]


async def test_a_call_that_never_returns_is_said_so_and_torn_down_when_it_does(make, caplog):
    runner = make(stop_timeout=0.1)
    runner.cls.block = threading.Event()
    runner.start()
    await eventually(lambda: "measure" in runner.cls.calls)
    assert await runner.stop() is False
    assert runner.stuck and "teardown" not in runner.cls.calls
    assert "still hasn't returned 0.1 seconds after the device was stopped" in caplog.text
    assert "teardown() failed" not in caplog.text
    assert await runner.finish() is False
    runner.cls.block.set()
    await eventually(lambda: not runner.stuck)
    assert await runner.finish() is True
    assert runner.cls.calls.count("teardown") == 1


async def test_a_listening_input_that_fails_is_set_up_again(make):
    runner = make("listener", retry_interval=0.02)
    runner.cls.calls.clear()
    runner.cls.fail = ConnectionError("not connected")
    runner.start()
    await eventually(lambda: runner.cls.calls.count("teardown") >= 2)
    assert runner.status.message == "ConnectionError: not connected"
    # What setup() opened is closed and opened again, since it may be what broke
    assert runner.cls.calls[:6] == ["setup", "listen", "teardown", "setup", "listen", "teardown"]
    runner.cls.fail = None
    await eventually(lambda: runner.status.state == RUNNING and len(runner.stored) >= 1)
    await runner.stop()


async def test_waiting_in_an_async_method_is_done_with_asyncio(make):
    context = make().context
    with pytest.raises(ModuleError, match="await asyncio.sleep"):
        context.sleep(1.5)
    # From a module's thread it waits as before
    await asyncio.to_thread(context.sleep, 0.01)


async def test_past_values_that_cant_be_read_are_the_modules_error_to_report(make, monkeypatch):
    from mycodo.daemon import context as context_module
    from mycodo.measurements import StoreError

    runner = make()
    measurement_id = runner.device.measurements[0].id
    asked = []

    async def unreachable(*arguments, **named):
        raise StoreError("InfluxDB can't be reached")

    async def never(*arguments, **named):
        asked.append("started")
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            asked.append("cancelled")
            raise

    monkeypatch.setattr(runner.context._store, "range", unreachable)
    with pytest.raises(ModuleError, match="Past values couldn't be read: InfluxDB can't be reached"):
        await asyncio.to_thread(runner.context.history, measurement_id, LONG_AGO)
    monkeypatch.setattr(runner.context._store, "range", never)
    monkeypatch.setattr(context_module, "HISTORY_TIMEOUT", 0.05)
    with pytest.raises(ModuleError, match="The store didn't answer in 0.05 seconds"):
        await asyncio.to_thread(runner.context.history, measurement_id, LONG_AGO)
    # The request isn't left running
    await eventually(lambda: asked == ["started", "cancelled"])


async def test_a_devices_log_lines_name_it_and_follow_its_log_level(make, database, caplog):
    import logging

    def debug(session, device):
        device.name, device.log_level = "Tent probe", "debug"

    def percent(session, device):
        device.name = "Humidity %"

    quiet, chatty, humidity = make(), make(changes=debug), make(changes=percent)
    with caplog.at_level(logging.DEBUG, logger="mycodo.device"):
        quiet.context.log.debug("raw bytes 0x1f")
        quiet.context.log.info("measured")
        chatty.context.log.debug("raw bytes 0x2a")
        # A % in the name isn't taken for a place where a value goes
        humidity.context.log.warning("Channel %s: the value %r wasn't stored", 0, "wet")
        humidity.context.log.info("at 100 %")
    assert "Probe: measured" in caplog.text
    assert "Tent probe: raw bytes 0x2a" in caplog.text
    assert "0x1f" not in caplog.text
    assert "Humidity %: Channel 0: the value 'wet' wasn't stored" in caplog.text
    assert "Humidity %: at 100 %" in caplog.text
