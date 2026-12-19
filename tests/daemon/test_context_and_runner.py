"""What a running module gets from the daemon, and how one Input is run."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from mycodo.daemon.context import DeviceContext, SavedState
from mycodo.daemon.runner import ERROR, RUNNING, STOPPED, InputRunner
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
    executor = ThreadPoolExecutor(max_workers=4)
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
            on_stored=stored.extend,
        )
        runner = InputRunner(module, context, executor, **arguments)
        runner.context, runner.cls, runner.stored = context, module.cls, stored
        runners.append(runner)
        return runner

    yield make
    for runner in runners:
        runner.cls.block = None
        runner.context.stop()
    executor.shutdown(wait=False)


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
        fahrenheit.transform = {"type": "equation", "expression": "x + 18"}
        humidity.transform = {"type": "linear", "from": [0, 1023], "to": [0, 100], "invert": True}

    runner = make(changes=change)
    time = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    runner.context.store({0: 194.0, 1: 1023}, time)
    runner.context.store({0: -50, 1: 0}, time + timedelta(minutes=1))
    # 194 + 18 = 212 fahrenheit, stored as 100 celsius
    assert await values_of(store, writer, runner.device, 0) == pytest.approx([100.0, -35.5555], rel=1e-4)
    assert await values_of(store, writer, runner.device, 1) == pytest.approx([0.0, 100.0])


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


async def test_other_devices_values_come_from_memory_and_from_the_store(make, store, writer):
    runner, other = make(), make()
    measurement_id = other.device.measurements[1].id
    now = datetime.now(UTC)
    assert runner.context.latest(measurement_id) is None
    for minutes, value in ((30, 50.0), (20, 52.0), (10, 54.0)):
        writer.add(Point(measurement_id, now - timedelta(minutes=minutes), value))
    await writer.flush()
    option = registry_option(measurement_id)
    assert runner.context.latest(option) == 54.0
    assert runner.context.latest(measurement_id, max_age=3600) == 54.0
    assert runner.context.latest(measurement_id, max_age=timedelta(minutes=5)) is None
    # Past values are asked of the store, from the module's thread
    history = await asyncio.to_thread(runner.context.history, option, now - timedelta(minutes=25))
    assert [value for _, value in history] == [52.0, 54.0]
    averaged = await asyncio.to_thread(runner.context.history, measurement_id, now - DAY, now, timedelta(days=2))
    assert [value for _, value in averaged] == [52.0]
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
    with pytest.raises(ModuleError, match="outputs isn't available"):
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
    assert (runner.status.state, runner.status.message) == (ERROR, "OSError: I2C bus error")
    runner.cls.fail_measure = ModuleError("The probe is dry")
    await eventually(lambda: runner.status.message == "The probe is dry")
    runner.cls.fail_measure = None
    await eventually(lambda: runner.status.state == RUNNING)
    errors = runner.status.errors
    await eventually(lambda: runner.cls.calls.count("measure") >= errors + 3)
    assert runner.status.errors == errors
    assert "Probe: OSError: I2C bus error" in caplog.text
    await runner.stop()
    assert len(await values_of(store, writer, runner.device, 1)) >= 2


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
    assert runner.cls.calls == ["listen", "teardown"]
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
