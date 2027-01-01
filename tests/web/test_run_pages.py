# The fixtures of other files are used by name
# ruff: noqa: F811
"""The log of a program's runs, on the pages and through the API."""

import asyncio
import re
from datetime import UTC, datetime, timedelta

import pytest

from mycodo.db import Device, ProgramRun
from mycodo.measurements import MemoryStore, Point, StoreError
from mycodo.registry import Registry
from mycodo.services.runs import Entry, Over, RunInfo, RunLog, Said
from mycodo.web import runs as pages
from tests.web.test_api import api, key_of, store  # noqa: F401
from tests.web.test_api import daemon as api_daemon  # noqa: F401
from tests.web.test_devices import client, daemon, log_in, token  # noqa: F401
from tests.web.test_runs import devices  # noqa: F401

BEGAN = datetime(2026, 12, 31, 9, 0, tzinfo=UTC)
KETTLE = "5d0c8a3e-0a8b-4c53-8a53-0d1b7c1e4f10"
PUMP = {"id": "pump", "name": "Pump", "on_off": True}
SETTINGS = {"kind": "temperature", "unit": "celsius", "others": [PUMP]}
UNITS = Registry.with_builtin().units


def after(minutes):
    return BEGAN + timedelta(minutes=minutes)


def one(minutes, what, step=2, name="Mash", round=1, **more):
    return Entry(after(minutes), what, f"s{step}", step, round, name, more)


ENTRIES = (
    one(0, "begins", 1, "Heat", value=66.0),
    one(12, "late", 1, "Heat"),
    one(20, "ends", 1, "Heat", how="reached", reached=True, entered=BEGAN.isoformat()),
    one(20, "begins", value=66.0, planned=3600.0, others={"pump": True, "gone": 5}),
    one(25, "set", value="pump", to=True, seconds=60.0),
    one(26, "more_time", seconds=300.0),
    one(27, "off", seconds=125.4),
    one(28, "goes_on"),
    one(29, "off", seconds=1200.0, went_on=True),
    one(30, "done", task="Lid off"),
    one(31, "done", task="Kettle full", sensor=True),
    one(85, "ends", how="time", reached=False, entered=after(20).isoformat(), undone=["Stir"]),
    one(85, "begins", 3, "Drain", value=None),
    one(85, "waits", 3, "Drain"),
)


def run(ended=None, how="", **more):
    about = {"measured": (), "note": "", "entries": len(ENTRIES)} | more
    return RunInfo("r1", "d1", "p1", "Brew day", SETTINGS, BEGAN, ended, how, **about)


def test_the_steps_of_a_run():
    rows, first = pages.steps_of(UNITS, run(), ENTRIES, after(90))
    assert first == [] and [(row.number, row.name, row.value) for row in rows] == [
        (1, "Heat", "66 °C"),
        (2, "Mash", "66 °C, Pump on"),
        (3, "Drain", ""),
    ]
    assert [(row.lasted, row.planned, row.how) for row in rows] == [
        ("20 min", "", "Over, it was at its value"),
        ("1 h 5 min", "1 h", "Over, its time was up"),
        ("5 min", "", ""),
    ]
    assert [one.text for one in rows[0].happened] == ["Not at its value in the time it should be"]
    assert [one.text for one in rows[1].happened] == [
        "Pump set by hand: on for 1 min",
        "5 min more",
        "Mycodo was off for 2 min 5 s",
        "Goes on",
        "Mycodo was off for 20 min, and it went on by itself",
        "Done: Lid off",
        "Done: Kettle full, by the measurement",
        "Not done: Stir",
    ]
    assert [one.text for one in rows[2].happened] == ['Waits for "Next step"']


def test_a_step_that_was_left_by_hand_and_one_that_passed_while_mycodo_was_off():
    entries = [
        one(0, "begins", 2, "Boil"),
        one(5, "moved", 2, "Boil"),
        one(5, "begins", 1, "Heat"),
        one(9, "ends", 1, "Heat", how="time", entered=after(5).isoformat()),
        one(12, "ends", 2, "Boil", how="time", entered=after(9).isoformat()),
        one(12, "begins", 3, "Drain"),
    ]
    rows, _ = pages.steps_of(UNITS, run(after(20), "off"), entries, after(99))
    assert [(row.number, row.lasted, row.how) for row in rows] == [
        (2, "5 min", "Left"),
        (1, "4 min", "Over, its time was up"),
        (2, "3 min", "Over, its time was up"),
        (3, "8 min", "Over, with the run"),
    ]
    # Of one whose oldest entries went, what's there still reads
    rows, first = pages.steps_of(UNITS, run(), entries[1:2] + entries[3:4], after(99))
    assert [one.text for one in first] == ["Put elsewhere by hand"] and rows[0].lasted == "4 min"


def test_what_was_measured_is_of_all_of_the_step():
    series = [pages.Series(KETTLE, "Kettle", "°C", float), pages.Series(KETTLE[:-1] + "1", "Other", "°C", float)]

    async def look():
        kept = MemoryStore()
        values = [(0, 20.0), (10, 40.0), (19, 66.0), (20, 65.0), (60, 67.5)]
        await kept.write([Point(KETTLE, after(minutes), value) for minutes, value in values])
        return [await pages.measure(kept, after(a), after(b), series) for a, b in ((0, 20), (20, 85), (85, 90), (5, 5))]

    found = asyncio.run(look())
    assert found == [[("20 °C", "42 °C", "66 °C"), ()], [("65 °C", "66.25 °C", "67.5 °C"), ()], [(), ()], [(), ()]]


# The pages


@pytest.fixture
def brewed(client, database, devices):
    device = devices.add("function", "run_program", name="Brewery")
    with database.write() as session:
        session.get(Device, device.id).enabled = True
    log = RunLog(database)
    log.write(Said(device.id, "r1", "p1", BEGAN, ENTRIES, keep=9))
    return device, log


def test_a_run_is_listed_and_shown(client, brewed):
    device, log = brewed
    here = f"/functions/{device.id}/runs"
    assert f'hx-get="{here}/newest"' in client.get(f"/functions/{device.id}").text
    for page in (client.get(here).text, client.get(f"{here}/newest").text):
        assert f"{here}/r1" in page and "Running" in page
    page = client.get(f"{here}/r1")
    assert page.status_code == 200
    assert "Done: Kettle full, by the measurement" in page.text and "planned: 1 h" in page.text
    assert "It runs, for" in page.text and f"{here}/r1/delete" not in page.text
    # A note, with whatever is typed in it
    form = {"csrf": token(page), "note": "Too <b>hot</b>"}
    assert client.post(f"{here}/r1/note", data=form).status_code == 303
    assert log.get("r1").note == "Too <b>hot</b>" and "Too &lt;b&gt;hot" in client.get(f"{here}/r1").text
    refused = client.post(f"{here}/r1/note", data=form | {"note": "x" * 5001})
    assert refused.status_code == 400 and "characters at most" in refused.text and "xxxx" in refused.text
    # It's deleted once it's over
    assert client.post(f"{here}/r1/delete", data=form).status_code == 409
    log.write(Said(device.id, "r1", "p1", BEGAN, (one(90, "finished", 0, ""),), after(90), Over.FINISHED))
    assert f"{here}/r1/delete" in client.get(f"{here}/r1").text
    assert "Its log and its note go" in client.get(f"{here}/r1/delete").text
    gone = client.post(f"{here}/r1/delete", data=form)
    assert gone.status_code == 303 and "The run is deleted." in client.get(gone.headers["location"]).text
    assert client.get(f"{here}/r1").status_code == 404


def test_a_run_is_only_found_with_its_own_function(client, brewed, devices):
    other = devices.add("function", "run_program", name="Other")
    assert client.get(f"/functions/{other.id}/runs/r1").status_code == 404
    timer = devices.add("function", "timer", name="Timer")
    assert client.get(f"/functions/{timer.id}/runs").status_code == 404
    assert client.get("/functions/nothing/runs").status_code == 404


def test_without_influxdb_the_rest_is_there(client, brewed, devices, database):
    device, _ = brewed
    probe = devices.add("input", "htu21d", name="Kettle").measurements[0]
    with database.write() as session:
        session.get(ProgramRun, "r1").measured = [probe.id, "gone"]
    page = client.get(f"/functions/{device.id}/runs/r1")
    assert page.status_code == 200 and "Lid off" in page.text and "Mycodo has no InfluxDB" in page.text


def test_what_was_measured_is_shown(api, database, monkeypatch, store):
    device = api.devices.add("function", "run_program", name="Brewery")
    probe = api.devices.add("input", "htu21d", name="Kettle").measurements[0]
    with database.write() as session:
        session.get(Device, device.id).enabled = True
        session.get(Device, device.id).options = {"measurement": {"measurement": probe.id}}
    RunLog(database).write(Said(device.id, "r1", "p1", BEGAN, ENTRIES, keep=9))
    asyncio.run(store.write([Point(probe.id, after(minutes), minutes / 1.0) for minutes in (1, 3, 8)]))
    where = f"/functions/{device.id}/runs/r1"
    log_in(api.browser, "kyle", "correct horse")
    # The page opens without it, and asks for each step's as it comes in sight
    page = api.browser.get(where).text
    asked = re.findall(r'hx-get="([^"]*/measured[^"]*)"', page)
    assert asked == [f"{where}/measured?step={index}" for index in range(3)] and "Lowest" not in page
    first = api.browser.get(asked[0]).text
    assert "Kettle: Temperature" in first and re.findall(r'nowrap">([^<]*)<', first) == ["1 °C", "4 °C", "8 °C"]
    assert all("Lowest" not in api.browser.get(f"{where}/measured?step={step}").text for step in (1, 9, -1))

    async def broken(*args):
        raise StoreError("InfluxDB can't be reached")

    monkeypatch.setattr(store, "aggregate", broken)
    assert "couldn't be read" in api.browser.get(asked[0]).text.replace("&#39;", "'")


# The API


def test_the_api_has_the_runs(api, database):
    device = api.devices.add("function", "run_program", name="Brewery")
    with database.write() as session:
        session.get(Device, device.id).enabled = True
    log = RunLog(database)
    log.write(Said(device.id, "r1", "p1", BEGAN, ENTRIES, keep=9))
    [listed] = api.get(f"/devices/{device.id}/runs").json()
    assert (listed["id"], listed["how"], listed["ended"], listed["device_id"]) == ("r1", "", None, device.id)
    found = api.get("/runs/r1").json()
    assert len(found["entries"]) == len(ENTRIES) and found["entries"][4]["more"]["to"] is True
    assert api.patch("/runs/r1", json={"note": "Good"}).json()["note"] == "Good"
    assert api.patch("/runs/r1", json={"note": "x" * 5001}).status_code >= 400
    refused = api.delete("/runs/r1")
    assert refused.status_code == 400 and "still runs" in refused.json()["error"]
    log.write(Said(device.id, "r1", "p1", BEGAN, (one(90, "finished", 0, ""),), after(90), Over.FINISHED))
    viewer = key_of(api, "monitor")
    assert api.delete("/runs/r1", key=viewer).status_code == 403
    assert api.delete("/runs/r1").status_code == 204
    assert api.get("/runs/r1").status_code == 404 and api.get("/devices/nothing/runs").status_code == 404
