# The fixtures of other files are used by name
# ruff: noqa: F811
"""At Set Times in the daemon: its Actions run, and each goes by the sun of its own place."""

from datetime import UTC, datetime

import pytest

from mycodo.db import Device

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


async def test_two_go_by_the_suns_of_two_places(daemon, devices, builtin, caplog):
    caplog.set_level("DEBUG")
    greenwich, sydney = {"latitude": 51.48, "longitude": 0.25}, {"latitude": -33.87, "longitude": 151.21}
    here = made(devices, "function", "at_time", "Here", times=[{"at": "sunset"} | greenwich])
    there = made(devices, "function", "at_time", "There", times=[{"at": "sunset"} | sydney])
    await daemon.start()
    for one in (here, there):
        await running(daemon, one)
        await eventually(lambda one=one: "(sunset). The sun today: up " in daemon.status_of(one.id).doing)
    before = daemon.status_of(here.id).doing, daemon.status_of(there.id).doing
    assert before[0].partition("sun today")[2] != before[1].partition("sun today")[2]
    # One that's changed goes by the other place, and leaves the other as it was
    devices.update(here.id, options={"times": [{"at": "sunset"} | sydney]})
    await daemon.reload(here.id)
    await eventually(lambda: daemon.status_of(here.id).doing == before[1])
    assert daemon.status_of(there.id).doing == before[1]
    # A log is sent to others who help: it doesn't say where
    assert "51.48" not in caplog.text and "151.21" not in caplog.text


async def test_one_without_coordinates_says_whats_missing(daemon, database, devices, builtin):
    """As one that was made before each had its own, where Mycodo's location was never entered."""
    lights = made(devices, "function", "at_time", "Lights", times=[{"at": "time", "time": "18:00"}])
    with database.write() as session:
        session.get(Device, lights.id).options = {"times": [{"at": "sunset", "minutes": 0}], "days": ["monday"]}
    await daemon.start()
    await eventually(lambda: daemon.status_of(lights.id).state == "error")
    assert "Enter the latitude and the longitude" in daemon.status_of(lights.id).message
