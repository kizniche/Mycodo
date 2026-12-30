"""The daemon: which devices it runs, taking up changes, its control API and its events."""

import asyncio
import json
import os
import signal
import subprocess
import sys
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import text

from mycodo.admin.status import daemon_status
from mycodo.config import Config
from mycodo.daemon import Daemon, DaemonError
from mycodo.daemon.api import _events, create_app
from mycodo.daemon.cli import main, notify
from mycodo.daemon.runner import Status
from mycodo.db import Database, Device, current_revision, head_revision, upgrade
from mycodo.measurements import InfluxDBStore
from mycodo.registry import Registry
from mycodo.services import DeviceService

from ..helpers import eventually

pytestmark = pytest.mark.anyio

LONG_AGO, FAR_AHEAD = datetime(2000, 1, 1, tzinfo=UTC), datetime(2100, 1, 1, tzinfo=UTC)


def active(devices, module_id="probe", kind="input", **options):
    device = devices.add(kind, module_id, options=options)
    return devices.update(device.id, enabled=True)


async def stored(daemon, device, channel=0):
    await daemon.writer.flush()
    measurement = next(m for m in device.measurements if m.channel == channel)
    return [point.value for point in await daemon.store.range(measurement.id, LONG_AGO, FAR_AHEAD)]


async def test_the_daemon_runs_the_active_inputs(daemon, devices):
    probe = active(devices, offset=-180)
    listener = active(devices, "listener")
    idle = devices.add("input", "probe", name="Not active")
    await daemon.start()
    await eventually(lambda: daemon.status_of(probe.id).last_values)
    await eventually(lambda: daemon.status_of(listener.id).state == "running")
    assert daemon.status_of(probe.id).last_values == {0: 32.0, 1: 55.0, 2: 10.0}
    assert daemon.status_of(idle.id) is None
    assert set(daemon.statuses()) == {probe.id, listener.id}
    status = daemon.status()
    assert status["devices"] == {"running": 2}
    assert status["measurements"]["store_reachable"] is True and status["loop_delay"] >= 0
    assert set(await stored(daemon, probe)) == {0.0}
    assert set(await stored(daemon, listener)) == {20.0}
    assert daemon.latest([probe.measurements[0].id, idle.measurements[0].id]).keys() == {probe.measurements[0].id}


async def test_stopping_stops_the_devices_and_writes_what_is_waiting(daemon, devices, store):
    probe = active(devices)
    await daemon.start()
    await eventually(lambda: daemon.status_of(probe.id).last_values)
    cls = daemon.registry.get("input", "probe").cls
    await daemon.stop()
    daemon.started_at = None
    assert cls.calls[-1] == "teardown"
    assert daemon.writer.pending == 0
    assert len(await store.range(probe.measurements[0].id, LONG_AGO, FAR_AHEAD)) >= 1


async def test_what_cant_be_run_says_why_without_stopping_the_rest(daemon, devices, database):
    probe = active(devices)
    relay = active(devices, "relay", kind="output")
    stale = active(devices)
    gone = active(devices)
    with database.write() as session:
        session.get(Device, stale.id).options = {"offset": "a lot"}
        session.get(Device, gone.id).module = "removed_module"
    await daemon.start()
    await eventually(lambda: daemon.status_of(probe.id).state == "running")
    await eventually(lambda: daemon.status_of(relay.id).state == "running")
    assert "saved options don't fit the module" in daemon.status_of(stale.id).message
    assert daemon.status_of(gone.id).message == "The module removed_module isn't installed, or its file can't be used"
    assert daemon.status()["devices"] == {"error": 2, "running": 2}


async def test_a_change_is_taken_up_when_the_daemon_is_told(daemon, devices):
    probe = devices.add("input", "probe")
    await daemon.start()
    assert daemon.statuses() == {}
    # Activated
    devices.update(probe.id, enabled=True)
    assert (await daemon.reload(probe.id)).state in ("starting", "running")
    await eventually(lambda: daemon.status_of(probe.id).last_values.get(0) == 212.0)
    # Its options changed
    devices.update(probe.id, options={"offset": 10})
    await daemon.reload(probe.id)
    await eventually(lambda: daemon.status_of(probe.id).last_values.get(0) == 222.0)
    assert daemon.registry.get("input", "probe").cls.calls.count("teardown") == 1
    # Deactivated
    devices.update(probe.id, enabled=False)
    assert await daemon.reload(probe.id) is None
    assert daemon.status_of(probe.id) is None
    # Its newest value stays, also with another name, but not once it's read as something else
    first = probe.measurements[0].id
    devices.update_measurements(probe.id, {first: {"name": "Air"}})
    await daemon.reload(probe.id)
    assert daemon.latest([first]).keys() == {first}
    volts = {"kind": "electrical_potential", "unit": "volt", "method": "equation", "equation": "x / 100"}
    devices.update_measurements(probe.id, {first: {"rescale": volts}})
    await daemon.reload(probe.id)
    assert daemon.latest([first]) == {}
    devices.update_measurements(probe.id, {first: {"rescale": {"method": "none"}}})
    # Deleted: its newest values are forgotten
    devices.update(probe.id, enabled=True)
    await daemon.reload(probe.id)
    await eventually(lambda: daemon.latest([probe.measurements[0].id]))
    devices.delete(probe.id)
    assert await daemon.reload(probe.id) is None
    assert daemon.latest([probe.measurements[0].id]) == {}
    assert await daemon.reload("00000000-0000-4000-8000-000000000000") is None


async def test_a_database_of_another_version_isnt_touched(daemon, database):
    with database.write() as session:
        session.execute(text("UPDATE alembic_version SET version_num = '9999'"))
    with pytest.raises(DaemonError, match="revision 9999 and this version of Mycodo needs") as error:
        await daemon.start()
    assert "Upgrade it, as the mycodo user: mycodo-daemon --upgrade-database" in str(error.value)
    assert daemon.started_at is None


async def test_listeners_hear_what_happens(daemon, devices):
    probe = active(devices)
    events = daemon.subscribe()
    await daemon.start()

    async def next_of(kind):
        while True:
            event = await asyncio.wait_for(events.get(), 10)
            if event["type"] == kind:
                return event

    assert (await next_of("status"))["state"] == "starting"
    measured = await next_of("measurements")
    assert measured["device"] == probe.id
    assert {point["measurement"] for point in measured["points"]} == {m.id for m in probe.measurements[:2]}
    assert measured["points"][0]["value"] == 100.0
    assert (await next_of("status"))["state"] == "running"
    devices.update(probe.id, enabled=False)
    await daemon.reload(probe.id)
    assert (await next_of("status"))["state"] == "stopped"
    # Said once
    await asyncio.sleep(0.05)
    assert [event for event in _drain(events) if event["type"] == "status"] == []
    daemon.unsubscribe(events)
    # A listener that doesn't keep up loses the oldest events, and the daemon goes on
    slow = daemon.subscribe()
    for number in range(slow.maxsize + 5):
        daemon._publish({"type": "status", "number": number})
    assert slow.qsize() == slow.maxsize and slow.get_nowait()["number"] == 5


async def test_the_event_stream_is_server_sent_events(daemon):
    stream = _events(daemon)
    assert await anext(stream) == ": connected\n\n"
    daemon._publish({"type": "status", "device": "d", "state": "running"})
    line = await anext(stream)
    assert line.startswith("event: status\ndata: ") and line.endswith("\n\n")
    assert json.loads(line.split("data: ", 1)[1]) == {"type": "status", "device": "d", "state": "running"}
    await stream.aclose()
    assert daemon._listeners == set()


async def test_the_control_api(daemon, devices):
    probe = active(devices)
    idle = devices.add("input", "probe")
    listener = active(devices, "listener")
    await daemon.start()
    await eventually(lambda: daemon.status_of(probe.id).last_values)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(create_app(daemon)), base_url="http://daemon") as api:
        status = (await api.get("/status")).json()
        assert status["devices"] == {"running": 2} and status["version"].startswith("9.")
        listed = (await api.get("/devices")).json()
        assert set(listed) == {probe.id, listener.id}
        assert listed[probe.id]["last_values"] == {"0": 212.0, "1": 55.0, "2": 10.0}
        assert (await api.get(f"/devices/{probe.id}")).json()["state"] == "running"
        assert (await api.get(f"/devices/{idle.id}")).status_code == 404

        measured = await api.post(f"/devices/{probe.id}/measure")
        assert measured.json() == {"values": {"0": 212.0, "1": 55.0, "2": 10.0}}
        assert (await api.post(f"/devices/{idle.id}/measure")).status_code == 404
        refused = await api.post(f"/devices/{listener.id}/measure")
        assert refused.status_code == 502 and "can't be asked to measure" in refused.json()["error"]
        daemon.registry.get("input", "probe").cls.fail_measure = OSError("I2C bus error")
        failed = await api.post(f"/devices/{probe.id}/measure")
        # With the error's name: a KeyError alone would say only 'address'
        assert (failed.status_code, failed.json()) == (502, {"error": "OSError: I2C bus error"})
        daemon.registry.get("input", "probe").cls.fail_measure = None

        temperature = probe.measurements[0].id
        latest = (await api.get("/measurements/latest", params={"id": [temperature, idle.measurements[0].id]})).json()
        assert list(latest) == [temperature] and latest[temperature]["value"] == 100.0
        assert (await api.get("/measurements/latest", params={"id": "x' or 1"})).status_code == 400

        devices.update(idle.id, enabled=True)
        reloaded = (await api.post(f"/devices/{idle.id}/reload")).json()
        assert reloaded["active"] is True and reloaded["status"]["state"] in ("starting", "running")
        devices.update(idle.id, enabled=False)
        assert (await api.post(f"/devices/{idle.id}/reload")).json() == {"active": False, "status": None}
        # A method that changed is taken: nothing goes by one yet
        assert (await api.post("/methods/a-method/changed")).status_code == 200


def _drain(queue):
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


async def test_stopping_ends_the_event_streams(daemon):
    stream = _events(daemon)
    assert await anext(stream) == ": connected\n\n"
    daemon.end_streams()
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(anext(stream), 5)
    # And one that's asked for afterwards ends at once
    late = _events(daemon)
    assert await anext(late) == ": connected\n\n"
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(anext(late), 5)
    assert daemon._listeners == set()


async def test_the_server_stops_while_a_page_is_following_the_events(daemon, devices):
    """As the daemon's command does it, on a TCP socket so it runs everywhere."""
    import socket

    import uvicorn

    from mycodo.daemon.cli import SHUTDOWN_TIMEOUT, _Server

    active(devices)
    await daemon.start()
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    config = uvicorn.Config(create_app(daemon), log_config=None, timeout_graceful_shutdown=SHUTDOWN_TIMEOUT)
    server = _Server(config)
    serving = asyncio.create_task(server.serve(sockets=[listener]))
    seen = []

    async def follow():
        async with (
            httpx.AsyncClient(timeout=None) as client,
            client.stream("GET", f"http://127.0.0.1:{port}/events") as events,
        ):
            async for line in events.aiter_lines():
                seen.append(line)

    following = asyncio.create_task(follow())
    await eventually(lambda: any(line.startswith("event: measurements") for line in seen))
    # What the command's signal handler does
    server.should_exit = True
    daemon.end_streams()
    await asyncio.wait_for(serving, 4)
    await asyncio.wait_for(following, 4)
    listener.close()


async def test_a_change_that_is_being_taken_up_doesnt_outlive_the_stop(daemon, devices):
    probe = devices.add("input", "probe")
    await daemon.start()
    devices.update(probe.id, enabled=True)
    reloading = asyncio.create_task(daemon.reload(probe.id))
    await daemon.stop()
    daemon.started_at = None
    await reloading
    assert daemon._runners == {}
    # Nothing is started after the stop
    assert await daemon.reload(probe.id) is None
    assert daemon._runners == {}


async def test_one_device_that_fails_to_stop_doesnt_cost_the_waiting_values(daemon, devices, store, caplog):
    probe, other = active(devices), active(devices)
    await daemon.start()
    await eventually(lambda: daemon.status_of(probe.id).last_values and daemon.status_of(other.id).last_values)

    runner = daemon._runners[probe.id]
    tear_down = runner._tear_down

    async def broken():
        runner._tear_down = tear_down
        raise RuntimeError("a bug in stopping")

    runner._tear_down = broken
    await daemon.stop()
    daemon.started_at = None
    assert "Probe didn't stop cleanly: a bug in stopping" in caplog.text
    assert daemon.writer.pending == 0
    assert len(await store.range(other.measurements[0].id, LONG_AGO, FAR_AHEAD)) >= 1
    # It's tried once more: both modules released their hardware, and no thread is left (checked after each test)
    assert daemon.registry.get("input", "probe").cls.calls.count("teardown") == 2


async def test_changes_the_daemon_wasnt_told_about_are_found(daemon, devices):
    probe, doomed = active(devices), active(devices)
    idle = devices.add("input", "probe")
    await daemon.start()
    await eventually(lambda: daemon.status_of(probe.id).last_values.get(0) == 212.0)
    await daemon.check_for_changes()
    assert daemon.registry.get("input", "probe").cls.calls.count("teardown") == 0
    # Changed, deleted and activated, and none of the three messages arrived
    devices.update(probe.id, options={"offset": 10})
    devices.delete(doomed.id)
    devices.update(idle.id, enabled=True)
    await daemon.check_for_changes()
    assert set(daemon.statuses()) == {probe.id, idle.id}
    await eventually(lambda: daemon.status_of(probe.id).last_values.get(0) == 222.0)
    await eventually(lambda: daemon.status_of(idle.id).last_values)
    assert daemon.latest([doomed.measurements[0].id]) == {}
    # And nothing is restarted when nothing changed
    teardowns = daemon.registry.get("input", "probe").cls.calls.count("teardown")
    await daemon.check_for_changes()
    assert daemon.registry.get("input", "probe").cls.calls.count("teardown") == teardowns
    devices.update(idle.id, enabled=False)
    await daemon.check_for_changes()
    assert set(daemon.statuses()) == {probe.id}


async def test_a_device_stuck_in_a_call_isnt_started_a_second_time(daemon, devices):
    import threading

    daemon._stop_timeout = 0.1
    probe = active(devices)
    cls = daemon.registry.get("input", "probe").cls
    cls.block = threading.Event()
    await daemon.start()
    await eventually(lambda: "measure" in cls.calls)
    devices.update(probe.id, options={"offset": 1})
    status = await daemon.reload(probe.id)
    assert status.state == "error"
    assert status.message == "A call of its module from before it was restarted still hasn't returned"
    assert cls.calls.count("setup") == 1
    # Once the call returns, the next look starts it again, after the old one's teardown
    block, cls.block = cls.block, None
    block.set()
    await eventually(lambda: not daemon._stuck[probe.id].stuck)
    await daemon.check_for_changes()
    await eventually(lambda: daemon.status_of(probe.id).last_values.get(0) == 213.0)
    assert cls.calls.count("teardown") == 1 and cls.calls.count("setup") == 2
    assert daemon._stuck == {}


async def test_devices_that_listen_dont_keep_the_others_waiting(daemon, devices):
    import threading

    # listen() doesn't return while its device runs. More of them than a shared pool of threads
    # would have had: the Input that measures still gets its turn, at once.
    daemon.registry.get("input", "listener").cls.pause = 0.5
    listeners = [active(devices, "listener") for _ in range(40)]
    probe = active(devices)
    await daemon.start()
    await eventually(lambda: daemon.status_of(probe.id).last_values)
    await eventually(lambda: all(daemon.status_of(listener.id).state == "running" for listener in listeners))
    # Each device's calls run in its own thread, named for it
    names = {thread.name for thread in threading.enumerate()}
    assert f"module-{probe.id}_0" in names and f"module-{listeners[0].id}_0" in names
    await daemon.stop()
    daemon.started_at = None
    # And every one of them ends with its device
    mine = {f"module-{device.id}_0" for device in [probe, *listeners]}
    await eventually(lambda: not any(thread.name in mine for thread in threading.enumerate()))


async def test_a_stuck_device_that_isnt_wanted_any_more_still_releases_its_hardware(daemon, devices):
    import threading

    daemon._stop_timeout = 0.1
    off, gone, kept = active(devices), active(devices), active(devices)
    cls = daemon.registry.get("input", "probe").cls
    cls.block = threading.Event()
    await daemon.start()
    await eventually(lambda: cls.calls.count("measure") == 3)
    # One deactivated, one deleted, and one that is still stuck when the daemon stops
    devices.update(off.id, enabled=False)
    devices.delete(gone.id)
    await daemon.check_for_changes()
    assert set(daemon._stuck) == {off.id, gone.id} and cls.calls.count("teardown") == 0
    block, cls.block = cls.block, None
    block.set()
    await eventually(lambda: not any(runner.stuck for runner in daemon._stuck.values()))
    await eventually(lambda: daemon.status_of(kept.id).last_values)
    await daemon.check_for_changes()
    assert daemon._stuck == {} and cls.calls.count("teardown") == 2
    assert set(daemon.statuses()) == {kept.id}
    # And at the stop: a device whose call returns while the daemon is stopping
    cls.block = threading.Event()
    measures = cls.calls.count("measure")
    await eventually(lambda: cls.calls.count("measure") > measures)
    devices.update(kept.id, enabled=False)
    await daemon.reload(kept.id)
    assert set(daemon._stuck) == {kept.id}
    cls.block.set()
    await eventually(lambda: not daemon._stuck[kept.id].stuck)
    await daemon.stop()
    daemon.started_at = None
    assert daemon._stuck == {} and cls.calls.count("teardown") == 3


async def test_a_restart_that_is_cut_off_still_lets_the_module_release_its_hardware(daemon, devices):
    import threading

    probe = active(devices)
    cls = daemon.registry.get("input", "probe").cls
    cls.block = threading.Event()
    await daemon.start()
    await eventually(lambda: "measure" in cls.calls)
    # As the server does with a request that is still open when its time to stop is over
    reloading = asyncio.create_task(daemon.reload(probe.id))
    await asyncio.sleep(0.05)
    reloading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reloading
    assert daemon._runners == {} and set(daemon._stuck) == {probe.id}
    cls.block.set()
    await eventually(lambda: not daemon._stuck[probe.id].stuck)
    await daemon.stop()
    daemon.started_at = None
    assert cls.calls.count("teardown") == 1


def test_leaving_gives_the_module_threads_a_moment_to_end(monkeypatch, caplog):
    import threading

    from mycodo.daemon import cli

    left = []
    monkeypatch.setattr(cli.os, "_exit", left.append)
    # A thread with nothing to do that was only just asked to end isn't a call that never returned
    ending = threading.Event()
    thread = threading.Thread(target=ending.wait, args=(10,), name="module_0")
    thread.start()
    threading.Timer(0.1, ending.set).start()
    assert cli._leave(0) == 0
    assert left == [] and "never returned" not in caplog.text
    # One that really doesn't return ends the process, so systemd doesn't have to
    monkeypatch.setattr(cli, "THREADS_TIMEOUT", 0.05)
    blocked = threading.Event()
    thread = threading.Thread(target=blocked.wait, args=(10,), name="module_1")
    thread.start()
    try:
        cli._leave(3)
    finally:
        blocked.set()
        thread.join()
    assert left == [3] and "Leaving with 1 module calls that never returned" in caplog.text


def write_config(tmp_path, url="http://127.0.0.1:9"):
    file = tmp_path / "mycodo.toml"
    data, run, cache = ((tmp_path / name).as_posix() for name in ("data", "run", "cache"))
    file.write_text(
        f'[paths]\ndata = "{data}"\nrun = "{run}"\ncache = "{cache}"\n\n'
        f'[influxdb]\nurl = "{url}"\ntoken = "not-a-real-token"\n',
        encoding="utf-8",
    )
    (tmp_path / "data").mkdir()
    return file


async def test_an_installations_daemon_is_made_from_its_settings(tmp_path, write_module):
    from .conftest import PROBE

    file = write_config(tmp_path)
    custom = tmp_path / "data" / "custom" / "inputs"
    custom.mkdir(parents=True)
    (custom / "probe.py").write_text("raise RuntimeError('run in the daemon')\n" + PROBE, encoding="utf-8")
    from mycodo.config import load

    daemon = Daemon.from_config(load(file))
    try:
        # A new installation's database is created, with the modules that come with Mycodo
        assert (tmp_path / "data" / "mycodo.db").exists()
        assert "system_cpu_load" in {module.id for module in daemon.registry.all()}
        assert all(module.source == "builtin" for module in daemon.registry.all())
        assert isinstance(daemon.store, InfluxDBStore)
        await daemon.start()
        assert daemon.status()["devices"] == {}
        # The user's own is read in a process of its own, which there's no service for here
        await eventually(lambda: daemon.registry.problems)
        assert "run in the daemon" not in str(daemon.registry.problems)
    finally:
        await daemon.stop()


def test_the_command_upgrades_the_database(tmp_path, caplog, new_database):
    file, copy = tmp_path / "mycodo.toml", tmp_path / "mycodo.db.before-a-release"
    file.write_text(
        f'[paths]\ndata = "{tmp_path.as_posix()}"\nrun = "{(tmp_path / "run").as_posix()}"\n', encoding="utf-8"
    )
    command = ["--config", str(file), "--upgrade-database", "--copy-to", str(copy)]
    upgrade(new_database, "0001")
    assert main(command) == 0
    assert current_revision(new_database) == head_revision()
    # As it was before, whole
    before = Database(copy)
    assert current_revision(before) == "0001"
    before.close()
    # Nothing to change: a copy all the same, for what the new version does to a device's options when it starts
    copy.unlink()
    assert main(command) == 0
    before = Database(copy)
    assert current_revision(before) == head_revision()
    before.close()
    # What can't be upgraded is left as it is, and said
    with new_database.write() as session:
        session.execute(text("UPDATE alembic_version SET version_num = '9999'"))
    copy.unlink(missing_ok=True)
    assert main(command) == 1
    assert "couldn't be upgraded, and is as it was: The database is from a newer version of Mycodo" in caplog.text
    # A copy that's there already isn't written over
    copy.write_text("mine", encoding="utf-8")
    assert main(command) == 1 and copy.read_text(encoding="utf-8") == "mine"


def test_the_command_says_whether_the_settings_were_changed_since_a_copy(tmp_path, capsys, caplog, new_database):
    """The version before can go on with them when they weren't. Asked while the daemon has the database open."""
    file, copy, own = tmp_path / "mycodo.toml", tmp_path / "mycodo.db.before-a-release", tmp_path / "another.db"
    file.write_text(f'[paths]\ndata = "{tmp_path.as_posix()}"\n', encoding="utf-8")
    command = ["--config", str(file), "--copy-database", str(tmp_path / "mycodo.db"), "--copy-to"]
    asked = ["--config", str(file), "--settings-changed-since"]
    upgrade(new_database)
    with new_database.write() as session:
        session.add(Device(id="one", kind="input", module="bme280", name="", module_options_version=2))
    assert main([*command, str(copy)]) == 0
    assert main([*asked, str(copy)]) == 0 and capsys.readouterr().out == "no\n"
    # And nothing is left beside the copy
    assert [found.name for found in tmp_path.glob(f"{copy.name}*")] == [copy.name]
    # What a user does isn't it: another device, another module's options, a name
    with new_database.write() as session:
        session.add(Device(id="two", kind="input", module="newer", name="", module_options_version=9))
        session.execute(text("UPDATE device SET name = 'Tent', options = '{\"a\": 1}' WHERE id = 'one'"))
    assert main([*asked, str(copy)]) == 0 and capsys.readouterr().out == "no\n"
    # A newer version of its module changed a device's options
    with new_database.write() as session:
        session.execute(text("UPDATE device SET module_options_version = 3 WHERE id = 'one'"))
    assert main([*asked, str(copy)]) == 0 and capsys.readouterr().out == "yes\n"
    # Or the tables aren't the same
    assert main([*command, str(own)]) == 0
    assert main([*asked, str(own)]) == 0 and capsys.readouterr().out == "no\n"
    before = Database(own)
    with before.write() as session:
        session.execute(text("UPDATE alembic_version SET version_num = '0001'"))
    before.close()
    assert main([*asked, str(own)]) == 0 and capsys.readouterr().out == "yes\n"
    # What can't be answered fails, and says why. A copy is never written over.
    assert main([*asked, str(tmp_path / "none")]) == 1 and capsys.readouterr().out == ""
    assert main([*command, str(own)]) == 1 and "is there already" in caplog.text
    assert main([*command[:3], str(tmp_path / "none"), "--copy-to", str(tmp_path / "x")]) == 1
    assert not (tmp_path / "none").exists() and not (tmp_path / "x").exists()


def test_an_upgrade_that_fails_says_so_and_leaves_nothing_half_done(tmp_path, caplog, new_database, monkeypatch):
    file, copy = tmp_path / "mycodo.toml", tmp_path / "copy"
    file.write_text(
        f'[paths]\ndata = "{tmp_path.as_posix()}"\nrun = "{(tmp_path / "run").as_posix()}"\n', encoding="utf-8"
    )
    upgrade(new_database, "0001")

    def full(self, other):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("pathlib.Path.replace", full)
    assert main(["--config", str(file), "--upgrade-database", "--copy-to", str(copy)]) == 1
    assert "couldn't be upgraded, and is as it was: [Errno 28] No space left on device" in caplog.text
    assert current_revision(new_database) == "0001" and not list(tmp_path.glob("copy*"))


def test_the_command_says_what_is_wrong_and_fails(tmp_path, capsys, caplog):
    assert main(["--config", str(tmp_path / "missing.toml")]) == 1
    assert "doesn't exist" in caplog.text
    # A data folder that isn't there is a line in the log, not a traceback
    file = tmp_path / "mycodo.toml"
    data, run = (tmp_path / "no-data").as_posix(), (tmp_path / "run").as_posix()
    file.write_text(f'[paths]\ndata = "{data}"\nrun = "{run}"\n', encoding="utf-8")
    if sys.platform != "win32":
        assert main(["--config", str(file)]) == 1
        assert f"The data folder {data} doesn't exist" in caplog.text
        # A daemon that didn't start doesn't leave its socket behind
        assert not (tmp_path / "run" / "daemon.sock").exists()
    with pytest.raises(DaemonError, match="data folder"):
        Daemon.from_config(Config(data_dir=tmp_path / "no-data", run_dir=tmp_path / "run"))
    with pytest.raises(SystemExit):
        main(["--version"])
    assert capsys.readouterr().out.startswith("Mycodo 9.")
    # Outside systemd, telling systemd is nothing
    os.environ.pop("NOTIFY_SOCKET", None)
    notify("READY=1")


@pytest.mark.skipif(sys.platform == "win32", reason="The daemon serves a Unix socket and is stopped with a signal")
async def test_the_real_daemon_measures_answers_on_its_socket_and_stops_cleanly(tmp_path):
    # InfluxDB can't be reached in this test: the daemon keeps the values and saves them when it stops
    file = write_config(tmp_path)
    config = Config(data_dir=tmp_path / "data", run_dir=tmp_path / "run")
    database = Database(config.database)
    upgrade(database)
    devices = DeviceService(database, Registry.with_builtin())
    cpu = devices.add("input", "system_cpu_load")
    devices.update(cpu.id, enabled=True, period=0.2)
    database.close()

    process = subprocess.Popen(
        [sys.executable, "-m", "mycodo.daemon.cli", "--config", str(file)], stderr=subprocess.PIPE, text=True
    )
    try:
        await eventually(lambda: config.daemon_socket.exists() or process.poll() is not None, timeout=60)
        assert process.poll() is None, process.stderr.read()
        transport = httpx.AsyncHTTPTransport(uds=str(config.daemon_socket))
        async with httpx.AsyncClient(transport=transport, base_url="http://daemon") as api:
            for _ in range(200):
                found = (await api.get(f"/devices/{cpu.id}")).json()
                if found.get("last_values"):
                    break
                await asyncio.sleep(0.05)
            assert found["state"] == "running" and set(found["last_values"]) == {"0", "1", "2"}
            status = (await api.get("/status")).json()
            assert status["devices"] == {"running": 1}
            latest = (await api.get("/measurements/latest", params={"id": cpu.measurements[0].id})).json()
            assert latest[cpu.measurements[0].id]["value"] >= 0
            # Only the mycodo user reaches the socket
            assert config.daemon_socket.stat().st_mode & 0o007 == 0
            # mycodo-admin status asks the same, with Python's own library
            asked = await asyncio.to_thread(daemon_status, config.daemon_socket)
            assert asked["devices"] == {"running": 1} and asked["version"] == status["version"]
            # A page that's following the events doesn't keep the daemon from stopping
            async with api.stream("GET", "/events") as events:
                lines = events.aiter_lines()
                assert await anext(lines) == ": connected"
                async for line in lines:
                    if line.startswith("event: measurements"):
                        break
                process.send_signal(signal.SIGTERM)
                code = await asyncio.to_thread(process.wait, 30)
    finally:
        if process.poll() is None:
            process.kill()
        errors = process.stderr.read()
    assert code == 0, errors
    assert not config.daemon_socket.exists()
    # What InfluxDB didn't take is saved for the next start
    saved = config.pending_measurements.read_text(encoding="utf-8").splitlines()
    assert len(saved) >= 3 and json.loads(saved[0])[0] in {m.id for m in cpu.measurements}


async def test_each_devices_newest_log_lines_are_kept_for_its_page(daemon, devices):
    import logging
    import threading

    from mycodo.daemon.devicelog import LINES

    probe = active(devices)
    other = devices.add("input", "probe")
    events = daemon.subscribe()
    await daemon.start()
    log = logging.getLogger(f"mycodo.device.{probe.id}")
    # From a module's own thread, as most lines are
    thread = threading.Thread(target=lambda: log.warning("No answer from %s", "0x76"))
    thread.start()
    thread.join()
    # A device that isn't active has lines too: why it couldn't be started, say
    logging.getLogger(f"mycodo.device.{other.id}").warning("Another device's line")
    (line,) = daemon.device_log.lines(probe.id)
    assert (line["level"], line["message"]) == ("warning", "No answer from 0x76")
    assert datetime.fromisoformat(line["time"]).tzinfo is not None
    # Listeners hear of it, so a page can ask for the lines again
    heard = None
    while heard is None or heard["type"] != "log" or heard["device"] != probe.id:
        heard = await asyncio.wait_for(events.get(), 10)
    assert (heard["level"], heard["message"]) == ("warning", "No answer from 0x76")
    daemon.unsubscribe(events)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(create_app(daemon)), base_url="http://daemon") as api:
        assert (await api.get(f"/devices/{probe.id}/log")).json() == {"lines": [line]}
        assert (await api.get(f"/devices/{other.id}/log")).json()["lines"][0]["message"] == "Another device's line"
        assert (await api.get("/devices/no-such-device/log")).json() == {"lines": []}
    # Only the newest are kept
    for number in range(LINES + 50):
        log.info("Line %s", number)
    kept = daemon.device_log.lines(probe.id)
    assert len(kept) == LINES and kept[0]["message"] == "Line 50" and kept[-1]["message"] == f"Line {LINES + 49}"
    # A stopped daemon keeps no more
    await daemon.stop()
    log.warning("After the daemon stopped")
    assert daemon.device_log.lines(probe.id)[-1]["message"] == f"Line {LINES + 49}"


def test_lines_are_kept_for_the_devices_heard_from_last():
    import logging

    from mycodo.daemon import devicelog

    kept = devicelog.DeviceLog()
    logger = logging.getLogger("mycodo.device.test-many")
    logger.propagate = False

    def line(device, message):
        kept.handle(logging.LogRecord(f"mycodo.device.{device}", logging.INFO, __file__, 1, message, (), None))

    for number in range(devicelog.DEVICES):
        line(f"device-{number}", "first")
    # The first device speaks again, then a new one appears: the one quiet the longest makes room
    line("device-0", "second")
    line("one-more", "first")
    assert [one["message"] for one in kept.lines("device-0")] == ["first", "second"]
    # A module that logs through a logger of its own under its device's still logs for the device,
    # and a very long line is cut
    kept.handle(logging.LogRecord("mycodo.device.device-0.driver", logging.INFO, __file__, 1, "x" * 5000, (), None))
    assert len(kept.lines("device-0")) == 3 and len(kept.lines("device-0")[-1]["message"]) == devicelog.LINE_MAX
    assert kept.lines("device-1") == [] and len(kept.lines("one-more")) == 1


async def test_one_device_that_takes_long_to_stop_doesnt_keep_another_from_starting(daemon, devices):
    slow, other = active(devices), devices.add("input", "async_probe")
    module = daemon.registry.get("input", "probe").cls
    await daemon.start()
    await eventually(lambda: daemon.status_of(slow.id).last_values)
    module.teardown_takes = 1.0
    try:
        stopping = asyncio.create_task(daemon.reload(slow.id))
        await asyncio.sleep(0.05)
        devices.update(other.id, enabled=True)
        await daemon.reload(other.id)
        assert not stopping.done() and daemon.status_of(other.id) is not None
        # The same device's own changes still wait for each other
        again = asyncio.create_task(daemon.reload(slow.id))
        await asyncio.sleep(0.05)
        assert not again.done()
        module.teardown_takes = 0
        await asyncio.gather(stopping, again)
        assert daemon.status_of(slow.id) is not None
    finally:
        module.teardown_takes = 0


async def test_the_loop_doesnt_wait_for_another_process_writing_to_the_database(daemon, devices, database):
    probe, other = active(devices), active(devices)
    await daemon.start()
    await eventually(lambda: daemon.status_of(probe.id).last_values)
    late, loop = [], asyncio.get_running_loop()

    async def watch():
        while True:
            due = loop.time() + 0.01
            await asyncio.sleep(0.01)
            late.append(loop.time() - due)

    watching = asyncio.create_task(watch())
    with database.write() as session:
        # As the web server does: the write lock is held for a while. A state is saved meanwhile (each
        # measurement saves one), a device is reloaded, and the database is looked at.
        session.execute(text("UPDATE device SET name = name"))
        daemon._runners[probe.id]._context.state["from the loop"] = 1
        meanwhile = asyncio.gather(daemon.reload(other.id), daemon.check_for_changes())
        await asyncio.sleep(0.6)
    watching.cancel()
    await meanwhile
    # Not a wait of the whole time: half of it leaves room for a slow system
    assert max(late) < 0.25


async def test_half_a_character_in_what_a_device_says_fails_no_answer(daemon, devices):
    """One device's words (a lone surrogate in them) don't cost the status of all."""
    device = devices.add("input", "probe")
    daemon._not_running[device.id] = Status(state="error", message="It said \ud800", errors=1)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(create_app(daemon)), base_url="http://daemon") as api:
        answer = await api.get("/devices")
        assert answer.status_code == 200 and answer.json()[device.id]["message"] == "It said ?"
