# The fixtures of other files are used by name
# ruff: noqa: F811
"""What the daemon logs of a program's runs."""

from datetime import timedelta
from types import SimpleNamespace

import pytest

from mycodo.services.runs import RunLog

from ..helpers import eventually
from .test_builtin_actions import builtin  # noqa: F401
from .test_methods import probe, service  # noqa: F401
from .test_run_program import (  # noqa: F401
    brew,
    brew_day,
    clock,
    computer,
    kettle,
    later_on,
    notes,
    shows,
    soaks,
)

pytestmark = pytest.mark.anyio

NOTHING = SimpleNamespace(measurement=None)
BOIL = {"name": "Boil", "value": 98, "length": 3600, "tasks": [{"text": "Hops", "after": 600}]}
COOL = {"name": "Cool", "value": 20, "length": 600}


@pytest.fixture
def log(database):
    return RunLog(database)


async def logged(log, device, *wanted, run=0):
    """What a run of a device has in the log by now, waited for: what happened, and in which step."""

    def there():
        found = log.of_device(device.id)
        return len(found) > run and [(one.what, one.step) for one in log.entries(found[run].id)] == list(wanted)

    try:
        await eventually(there)
    except AssertionError:
        found = log.of_device(device.id)
        entries = [(one.what, one.step) for one in log.entries(found[run].id)] if len(found) > run else found
        raise AssertionError(entries) from None
    return log.of_device(device.id)[run]


async def test_a_run_is_logged_from_its_first_step_to_its_end(daemon, devices, notes, clock, service, log):
    method = brew_day(service, BOIL, COOL)
    device = brew(devices, method, NOTHING)
    await daemon.start()
    run = await logged(log, device, ("begins", 1))
    assert (run.program, run.method_id, run.ended) == ("Brew day", method.id, None)
    assert run.settings["kind"] == "temperature"
    clock.on(minutes=11)
    task = method.rows[0].options["tasks"][0]["id"]
    await daemon.command(device.id, "done", {"task": task})
    await daemon.command(device.id, "stop", {})
    await daemon.command(device.id, "resume", {})
    happened = [("begins", 1), ("done", 1), ("stopped", 1), ("goes_on", 1)]
    await logged(log, device, *happened)
    clock.on(hours=2)
    await daemon.command(device.id, "start_over", {})
    # The one before is over then: both steps had passed by the clock
    await eventually(lambda: len(log.of_device(device.id)) == 2)
    now, before = log.of_device(device.id)
    assert now.ended is None and before.ended is not None and before.how in ("again", "finished")


async def test_one_thats_finished_and_one_thats_deactivated(daemon, devices, notes, clock, service, log):
    device = brew(devices, brew_day(service, COOL), NOTHING)
    await daemon.start()
    await logged(log, device, ("begins", 1))
    clock.on(minutes=20)
    await daemon.reload(device.id)
    run = await logged(log, device, ("begins", 1), ("ends", 1), ("finished", 0))
    assert run.how == "finished" and run.ended - run.began == timedelta(seconds=600)
    await daemon.command(device.id, "start_over", {})
    await logged(log, device, ("begins", 1))
    devices.update(device.id, enabled=False)
    await daemon.reload(device.id)
    await eventually(lambda: log.of_device(device.id)[0].how == "off")
    # Active again, it's another run
    devices.update(device.id, enabled=True)
    await daemon.reload(device.id)
    await eventually(lambda: len(log.of_device(device.id)) == 3)


async def test_what_happened_while_mycodo_was_off(
    daemon, devices, database, builtin, notes, clock, service, kettle, store, tmp_path, computer, log
):
    device = brew(devices, soaks(service), kettle)
    await daemon.start()
    await logged(log, device, ("begins", 1))
    await daemon.stop()
    clock.on(hours=5)
    computer.seconds += 5 * 3600
    later = await later_on(daemon, database, builtin, store, clock, tmp_path)
    try:
        await logged(log, device, ("begins", 1), ("off", 1))
        off = log.entries(log.of_device(device.id)[0].id)[-1]
        assert off.more["seconds"] == pytest.approx(5 * 3600, abs=60)
        await later.command(device.id, "resume", {})
        await logged(log, device, ("begins", 1), ("off", 1), ("goes_on", 1))
    finally:
        await later.stop()
    assert log.of_device(device.id)[0].measured == (kettle.measurement["measurement"],)


@pytest.mark.parametrize("minutes, entries", [(20, [("begins", 1), ("off", 1)]), (1, [("begins", 1)])])
async def test_a_short_time_off_is_logged_too(
    daemon, devices, database, builtin, notes, clock, service, kettle, store, tmp_path, computer, log, minutes, entries
):
    # It goes on by itself then. A restart of a moment isn't worth a line
    device = brew(devices, soaks(service), kettle)
    await daemon.start()
    await logged(log, device, ("begins", 1))
    await daemon.stop()
    clock.on(minutes=minutes)
    computer.seconds += minutes * 60
    later = await later_on(daemon, database, builtin, store, clock, tmp_path)
    try:
        await logged(log, device, *entries)
        found = log.entries(log.of_device(device.id)[0].id)[-1].more
        assert ("went_on" in found) is (minutes == 20)
    finally:
        await later.stop()


async def test_another_program_goes_on_in_the_same_run(daemon, devices, notes, clock, service, log):
    method = brew_day(service, BOIL, COOL)
    device = brew(devices, method, NOTHING)
    await daemon.start()
    await logged(log, device, ("begins", 1))
    rows = [{**row.options, "id": row.id} for row in method.rows]
    service.set_rows(method.id, [rows[0] | {"value": 97}, rows[1]])
    await daemon.method_changed(method.id)
    run = await logged(log, device, ("begins", 1), ("program", 1))
    assert run.ended is None


async def test_none_are_logged_where_none_are_kept(daemon, devices, notes, clock, service, log):
    device = brew(devices, brew_day(service, BOIL), NOTHING, keep_runs=0)
    await daemon.start()
    await shows(daemon, device, "Boil, until ")
    await daemon.command(device.id, "stop", {})
    assert log.of_device(device.id) == []
