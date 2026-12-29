# The fixtures of other files are used by name
# ruff: noqa: F811
"""At Set Times in the daemon: its Actions run, and it follows the location."""

from datetime import UTC, datetime

import pytest

from mycodo.daemon.daemon import Daemon

from ..helpers import eventually
from .test_builtin_actions import add, builtin, made, on  # noqa: F401
from .test_outputs import running, valves  # noqa: F401
from .test_sharing import at

pytestmark = pytest.mark.anyio


async def test_it_switches_at_its_time(daemon, devices, valves, builtin, registry, monkeypatch):
    # A clock that's two seconds before 18:00 as the test begins
    ahead = datetime(2026, 12, 29, 17, 59, 58, tzinfo=UTC) - datetime.now(UTC)

    class Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + ahead

    # Mycodo loads the module from its file: what's imported here would be another copy
    its = registry.find("function", "at_time").cls.run.__globals__
    monkeypatch.setitem(its, "datetime", Now)
    monkeypatch.setitem(its, "system_zone", lambda: UTC)
    tank = add(devices)
    lights = made(devices, "function", "at_time", "Lights", times=[{"at": "time", "time": "18:00"}])
    made(devices, "action", "output", "On", lights, channel=on(tank.channels[0]), do="on", lasts="until")
    await daemon.start()
    await running(daemon, lights)
    await eventually(lambda: daemon.status_of(lights.id).doing == "Next: today at 18:00")
    await at(daemon, tank, "on", by="Lights")
    assert daemon.status_of(lights.id).doing == "Ran its Actions for 18:00. Next: tomorrow at 18:00"


async def test_it_follows_the_location(daemon, devices, valves, builtin, database, registry, store, caplog):
    caplog.set_level("INFO")
    lights = made(devices, "function", "at_time", "Lights", times=[{"at": "sunset"}])
    other = made(devices, "function", "at_time", "Feed", times=[{"at": "time", "time": "18:00"}])
    await daemon.start()
    await eventually(lambda: "where it is" in daemon.status_of(lights.id).message)
    assert daemon.status_of(lights.id).doing == "No time to come"
    await running(daemon, other)
    daemon.settings.set_location(51.48, 0.0)
    await daemon.location_changed()
    await eventually(lambda: "(sunset)" in daemon.status_of(lights.id).doing)
    greenwich = daemon.status_of(lights.id).doing
    assert not daemon.status_of(lights.id).message
    daemon.settings.set_location(-33.87, 151.21)
    await daemon.location_changed()
    await eventually(lambda: daemon.status_of(lights.id).doing != greenwich)
    # The log says that it was changed, and not where to
    assert "The location was changed" in caplog.text and "33.87" not in caplog.text and "51.48" not in caplog.text
    sydney = daemon.status_of(lights.id).doing
    # A message that was lost is made up for
    daemon.settings.set_location(51.48, 0.0)
    await daemon.check_for_changes()
    await eventually(lambda: daemon.status_of(lights.id).doing == greenwich)
    daemon.settings.set_location(-33.87, 151.21)
    await daemon.stop()
    # It's known from the start
    after = Daemon(database, registry, store, write_interval=0.02)
    await after.start()
    try:
        await eventually(lambda: after.status_of(lights.id).doing == sydney)
    finally:
        await after.stop()
