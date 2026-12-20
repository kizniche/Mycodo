"""The web interface and a running daemon together: a device is added, set up and watched from the pages."""

import re

import httpx
import pytest
from argon2 import PasswordHasher

from mycodo.config import Config
from mycodo.daemon.api import create_app as create_api
from mycodo.web.app import create_app as create_web
from mycodo.web.daemon import DaemonClient

from ..helpers import eventually

pytestmark = pytest.mark.anyio

QUICK = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


def token(page):
    return re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)


async def test_a_device_is_added_set_up_and_watched_from_the_pages(daemon, database, registry, tmp_path):
    await daemon.start()
    # The web server's line to the daemon, to this daemon's control API without a socket in between
    line = DaemonClient(tmp_path / "daemon.sock")
    await line.close()
    line._client = httpx.AsyncClient(transport=httpx.ASGITransport(create_api(daemon)), base_url="http://daemon")
    config = Config(data_dir=tmp_path, run_dir=tmp_path / "run")
    web = create_web(config, database=database, daemon=line, hasher=QUICK, registry=registry)
    probe = registry.get("input", "probe").cls
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web), base_url="http://mycodo.test") as browser:
        first = {"name": "kyle", "password": "correct horse", "password_again": "correct horse"}
        made = await browser.post("/setup", data=first | {"csrf": token(await browser.get("/setup"))})
        assert made.headers["location"] == "/inputs"
        csrf = token(await browser.get("/system"))
        assert "Daemon is running" in (await browser.get("/live/daemon")).text

        added = await browser.post("/inputs/add", data={"csrf": csrf, "module": "probe"})
        path = added.headers["location"].split("?")[0]
        device_id = path.rsplit("/", 1)[1]
        form = {"csrf": csrf, "name": "Bench probe", "period": "0.05", "log_level": "info"}
        saved = await browser.post(path, data=form | {"shown.offset": "1", "option.offset": "9"})
        assert saved.status_code == 303 and daemon.status_of(device_id) is None
        assert ">Inactive<" in (await browser.get(path + "/state")).text

        # Activated from its page: the daemon is told, and runs it with the options that were saved
        assert (await browser.post(path + "/active", data={"csrf": csrf, "active": "on"})).status_code == 303
        await eventually(lambda: daemon.status_of(device_id) is not None and daemon.status_of(device_id).last_values)
        state = (await browser.get(path + "/state")).text
        # The probe reports 212 + 9 °F: stored and shown in °C. The measurement that's off isn't shown.
        assert ">Running<" in state and "<b>105.0</b> °C" in state and "<b>55.00</b> %" in state
        assert "Dew point" not in state
        listed = (await browser.get("/inputs")).text
        assert "Bench probe" in listed and ">Running<" in listed and "<b>105.0</b> °C" in listed
        assert "1 running" in (await browser.get("/system")).text

        # Shown in another unit, without anything about what's stored changing
        device = daemon.devices.get(device_id)
        temperature, humidity = device.measurements[0].id, device.measurements[1].id
        shown = {
            "csrf": csrf,
            f"enabled.{temperature}": "1",
            f"unit.{temperature}": "fahrenheit",
            f"enabled.{humidity}": "1",
        }
        assert (await browser.post(path + "/measurements", data=shown)).status_code == 303
        await eventually(lambda: daemon.status_of(device_id) is not None and daemon.status_of(device_id).last_values)
        assert "<b>221.0</b> °F" in (await browser.get(path + "/state")).text

        # Measure now: what the module reports, in the module's own units
        measured = await browser.post(path + "/measure", headers={"X-CSRF-Token": csrf})
        assert "Measured just now:" in measured.text and "<b>221.0</b> °F" in measured.text

        # A device that fails says why: in its state, in its own log lines, and when it's asked to measure
        probe.fail_measure = OSError("I2C bus error")
        try:
            await eventually(lambda: daemon.status_of(device_id).state == "error")
            state = (await browser.get(path + "/state")).text
            assert ">Error<" in state and "I2C bus error" in state
            log = (await browser.get(path + "/log")).text
            assert "Bench probe: OSError: I2C bus error" in log and '<div class="line error">' in log
            failed = await browser.post(path + "/measure", headers={"X-CSRF-Token": csrf})
            assert "It didn't measure: OSError: I2C bus error" in failed.text
            assert "1 device in error" in (await browser.get("/live/daemon")).text
        finally:
            probe.fail_measure = None
        await eventually(lambda: daemon.status_of(device_id).state == "running")

        # Deactivated, then deleted: the daemon stops it both times it's told
        assert (await browser.post(path + "/active", data={"csrf": csrf, "active": "off"})).status_code == 303
        assert daemon.status_of(device_id) is None
        assert ">Inactive<" in (await browser.get(path + "/state")).text
        asked = await browser.post(path + "/measure", headers={"X-CSRF-Token": csrf})
        assert "It didn't measure: The device isn&#39;t running" in asked.text
        assert (await browser.post(path + "/delete", data={"csrf": csrf})).headers["location"] == "/inputs"
        assert daemon.devices.all("input") == []
    await line.close()
