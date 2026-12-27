"""The web interface and a running daemon together: a device is added, set up and watched from the pages."""

import asyncio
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
        form = {"csrf": csrf, "name": "Bench probe", "period": "0.1", "log_level": "info"}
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


async def test_an_output_is_switched_from_its_page_and_the_api(daemon, database, registry, write_module, tmp_path):
    from .test_outputs import VALVES

    valves = registry.add_file(write_module(VALVES, "valves.py"), "builtin").cls
    await daemon.start()
    line = DaemonClient(tmp_path / "daemon.sock")
    await line.close()
    line._client = httpx.AsyncClient(transport=httpx.ASGITransport(create_api(daemon)), base_url="http://daemon")
    config = Config(data_dir=tmp_path, run_dir=tmp_path / "run")
    web = create_web(config, database=database, daemon=line, hasher=QUICK, registry=registry)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web), base_url="http://mycodo.test") as browser:
        first = {"name": "kyle", "password": "correct horse", "password_again": "correct horse"}
        await browser.post("/setup", data=first | {"csrf": token(await browser.get("/setup"))})
        csrf = token(await browser.get("/system"))
        added = await browser.post("/outputs/add", data={"csrf": csrf, "module": "valves"})
        path = added.headers["location"].split("?")[0]
        device_id = path.rsplit("/", 1)[1]
        assert (await browser.post(path + "/active", data={"csrf": csrf, "active": "on"})).status_code == 303
        await eventually(
            lambda: daemon.status_of(device_id) is not None and daemon.status_of(device_id).state == "running"
        )
        inlet = next(channel for channel in daemon.channel_states() if channel.number == 0)
        # Switched from the page: the daemon's channel, and its module, are on
        page = await browser.post(
            f"{path}/channels/{inlet.id}/set", data={"csrf": csrf, "state": "on"}, headers={"HX-Request": "1"}
        )
        assert '<span class="tag running">On</span>' in page.text and "by the user kyle" in page.text
        assert valves.hardware[0] is True and inlet.by == "the user kyle"
        # And through the API, with what the daemon answers checked against what the API says it gives
        users = web.state.users
        key = users.add_api_key(users.all()[0].id, "tests")[0]
        headers = {"Authorization": f"Bearer {key}"}
        listed = (await browser.get("/api/v1/channels", headers=headers)).json()
        assert {one["state"] for one in listed if one["channel"] == inlet.id} == {"on"}
        off = await browser.post(f"/api/v1/channels/{inlet.id}/set", json={"state": "off"}, headers=headers)
        assert off.status_code == 200 and off.json()["by"] == "the user kyle, through the API"
        assert valves.hardware[0] is False
        # A channel that isn't there is 404, as asking for it is; a time too long switches nothing
        missing = await browser.post("/api/v1/channels/no-such-channel/set", json={"state": "on"}, headers=headers)
        assert missing.status_code == 404
        held = await browser.post("/api/v1/channels/no-such-channel/hold", json={"hold": "off"}, headers=headers)
        assert held.status_code == 404
        long = await browser.post(
            f"/api/v1/channels/{inlet.id}/set", json={"state": "on", "duration": 1e12}, headers=headers
        )
        assert long.status_code == 400 and "at most" in long.json()["error"] and valves.hardware[0] is False
        # Not a number, typed on the page: said, and nothing sent
        for typed in ("nan", "inf"):
            page = await browser.post(
                f"{path}/channels/{inlet.id}/set",
                data={"csrf": csrf, "state": "on", "duration": typed},
                headers={"HX-Request": "1"},
            )
            assert "A duty cycle and a time are numbers" in page.text and valves.hardware[0] is False
    await line.close()


async def test_a_function_and_its_actions_are_set_up_and_run_from_the_pages(
    daemon, database, registry, write_module, tmp_path
):
    from pathlib import Path

    import mycodo.builtin

    from .test_outputs import VALVES

    valves = registry.add_file(write_module(VALVES, "valves.py"), "builtin").cls
    folder = Path(mycodo.builtin.__file__).parent
    registry.add_directory(folder / "actions", "builtin")
    registry.add_directory(folder / "functions", "builtin")
    assert registry.problems == {}
    await daemon.start()
    line = DaemonClient(tmp_path / "daemon.sock")
    await line.close()
    line._client = httpx.AsyncClient(transport=httpx.ASGITransport(create_api(daemon)), base_url="http://daemon")
    config = Config(data_dir=tmp_path, run_dir=tmp_path / "run")
    web = create_web(config, database=database, daemon=line, hasher=QUICK, registry=registry)

    def running(device_id):
        return daemon.status_of(device_id) is not None and daemon.status_of(device_id).state == "running"

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web), base_url="http://mycodo.test") as browser:
        first = {"name": "kyle", "password": "correct horse", "password_again": "correct horse"}
        await browser.post("/setup", data=first | {"csrf": token(await browser.get("/setup"))})
        csrf = token(await browser.get("/system"))

        async def added(address, module):
            answer = await browser.post(address, data={"csrf": csrf, "module": module})
            assert answer.status_code == 303, answer.text[-600:]
            path = answer.headers["location"].split("?")[0]
            return path, path.rsplit("/", 1)[1]

        async def activated(path):
            assert (await browser.post(path + "/active", data={"csrf": csrf, "active": "on"})).status_code == 303

        board, board_id = await added("/outputs/add", "valves")
        await activated(board)
        await eventually(lambda: running(board_id))
        inlet = next(channel for channel in daemon.channel_states() if channel.number == 0)
        evening, evening_id = await added("/functions/add", "run_actions")
        named = {"csrf": csrf, "name": "Evening", "log_level": "info"}
        assert (await browser.post(evening, data=named)).status_code == 303

        # Three Actions, added from the Function's page and set up on their own: open the inlet, wait, say so
        opens, opens_id = await added(evening + "/actions/add", "output")
        waits, waits_id = await added(evening + "/actions/add", "wait")
        says, says_id = await added(evening + "/actions/add", "log")
        form = (await browser.get(opens)).text
        assert f'<option value="{inlet.id}">' in form and "Save and activate" in form

        def typed(name, **options):
            sent = {"csrf": csrf, "name": name, "log_level": "info", "activate": "1"}
            for option, value in options.items():
                sent |= {f"shown.{option}": "1", f"option.{option}": value}
            return sent

        for path, form in (
            (opens, typed("Open the inlet", channel=inlet.id, do="on", lasts="until")),
            (waits, typed("Let it fill", seconds="0.1")),
        ):
            saved = await browser.post(path, data=form)
            assert (saved.status_code, saved.headers["location"]) == (303, path + "?saved=active"), saved.text[-800:]
        # The third is saved and left as it was added: not active
        left = typed("Say so", text="The tank is full")
        del left["activate"]
        assert (await browser.post(says, data=left)).headers["location"] == says + "?saved=1"

        # Nothing runs before the Function does
        listed = (await browser.get(evening + "/actions")).text
        assert listed.count(">Active<") == 2 and ">Not active<" in listed and "Run now" not in listed
        refused = await browser.post(opens + "/run", data={"csrf": csrf})
        assert "isn't running" in refused.text.replace("&#39;", "'") and valves.hardware.get(0) is not True
        await activated(evening)
        await eventually(lambda: running(evening_id) and running(opens_id) and running(waits_id))
        assert daemon.status_of(says_id) is None

        # Run from the Function's page, with its command: the list runs in the daemon, in its order
        ran = await browser.post(evening + "/commands/run_now", data={"csrf": csrf})
        assert ran.status_code == 200 and 'role="status"' in ran.text
        await eventually(lambda: daemon.status_of(waits_id).last_run_at is not None)
        assert valves.hardware[0] is True
        assert next(channel for channel in daemon.channel_states() if channel.number == 0).state == "on"
        listed = (await browser.get(evening + "/actions")).text
        assert "Waited" in listed and "Run now" in listed and "1 of the Actions isn't active" in listed
        # What each did is in the Function's log, and the one that isn't active was left out
        log = (await browser.get(evening + "/log")).text
        assert "Open the inlet" in log and "The tank is full" not in log
        state = (await browser.get(opens + "/state")).text
        assert ">Active<" in state and "Its last run: On until something switches it" in state
        # Who has the inlet chosen is on the Output's page, and what the Function uses on its own
        assert "Evening" in (await browser.get(board)).text
        assert "Uses (1)" in " ".join(re.sub("<[^>]+>", " ", (await browser.get(evening)).text).split())

        # The last one activated, moved to the front, and run on its own: not waited for
        await activated(says)
        await eventually(lambda: running(says_id))
        assert (await browser.post(says + "/move", data={"csrf": csrf, "after": ""})).status_code == 303
        rows = (await browser.get(evening + "/actions")).text
        order = re.findall(rf'<a href="{evening}/actions/[0-9a-f-]+">([^<]+)</a>', rows)
        assert order == ["Say so", "Open the inlet", "Let it fill"]
        await eventually(lambda: running(says_id))
        alone = await browser.post(says + "/run", data={"csrf": csrf})
        assert "Say so is started. What it did is in the log of Evening." in alone.text
        await eventually(lambda: daemon.status_of(says_id).last_run_at is not None)

        async def logged():
            return "The tank is full" in (await browser.get(evening + "/log")).text

        for _ in range(100):
            if await logged():
                break
            await asyncio.sleep(0.02)
        assert await logged()

        # Through the API too: the list as it's ordered, and a run that's started
        users = web.state.users
        headers = {"Authorization": f"Bearer {users.add_api_key(users.all()[0].id, 'tests')[0]}"}
        through = (await browser.get(f"/api/v1/devices/{evening_id}/actions", headers=headers)).json()
        assert [(one["name"], one["state"]) for one in through] == [
            ("Say so", "running"),
            ("Open the inlet", "running"),
            ("Let it fill", "running"),
        ]
        assert through[0]["doing"] and through[0]["last_run_at"]
        started = await browser.post(f"/api/v1/devices/{evening_id}/actions/run", headers=headers)
        assert started.json() == {"started": True}
        commands = (await browser.get(f"/api/v1/devices/{evening_id}/commands", headers=headers)).json()
        assert [one["id"] for one in commands] == ["run_now"]
        # The clock is right here, and saying so is taken
        assert (await browser.post("/api/v1/clock/right", headers=headers)).json() == {"right": True}
        assert (await browser.post("/clock/right", data={"csrf": csrf, "back": evening})).headers["location"] == evening

        # Deleted from its page: it's gone from the daemon, and the rest still run
        assert (await browser.post(says + "/delete", data={"csrf": csrf})).status_code == 303
        await eventually(lambda: daemon.status_of(says_id) is None)
        assert running(opens_id) and running(evening_id)
    await line.close()


async def test_an_inputs_actions_are_added_ordered_and_deleted_without_starting_it_again(
    daemon, database, registry, tmp_path
):
    from pathlib import Path

    import mycodo.builtin

    registry.add_directory(Path(mycodo.builtin.__file__).parent / "actions", "builtin")
    assert registry.problems == {}
    probe = registry.get("input", "probe").cls
    await daemon.start()
    line = DaemonClient(tmp_path / "daemon.sock")
    await line.close()
    line._client = httpx.AsyncClient(transport=httpx.ASGITransport(create_api(daemon)), base_url="http://daemon")
    config = Config(data_dir=tmp_path, run_dir=tmp_path / "run")
    web = create_web(config, database=database, daemon=line, hasher=QUICK, registry=registry)

    def running(device_id):
        return daemon.status_of(device_id) is not None and daemon.status_of(device_id).state == "running"

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web), base_url="http://mycodo.test") as browser:
        first = {"name": "kyle", "password": "correct horse", "password_again": "correct horse"}
        await browser.post("/setup", data=first | {"csrf": token(await browser.get("/setup"))})
        csrf = token(await browser.get("/system"))

        async def added(address, module):
            answer = await browser.post(address, data={"csrf": csrf, "module": module})
            path = answer.headers["location"].split("?")[0]
            return path, path.rsplit("/", 1)[1]

        async def post(path, **sent):
            answer = await browser.post(path, data={"csrf": csrf} | sent)
            assert answer.status_code == 303, answer.text[-600:]

        bench, bench_id = await added("/inputs/add", "probe")
        # A period long enough that nothing is measured meanwhile but the first
        await post(bench, name="Bench", period="3600", log_level="info")
        await post(bench + "/active", active="on")
        await eventually(lambda: running(bench_id) and daemon.status_of(bench_id).last_values)

        def its_own():
            """How often the sensor was set up and let go of."""
            return probe.calls.count("setup"), probe.calls.count("teardown")

        def order():
            """The Input's Actions as the daemon has them."""
            return [step.id for step in daemon._lists[bench_id]._steps[""]]

        assert its_own() == (1, 0)
        # Its Actions are added, set up, activated, put in another order and deleted: the sensor is left alone
        says, says_id = await added(bench + "/actions/add", "log")
        waits, waits_id = await added(bench + "/actions/add", "wait")
        typed = {"shown.text": "1", "option.text": "It's {value}"}
        await post(says, name="Say it", log_level="info", activate="1", **typed)
        await post(
            waits, name="A while", log_level="info", activate="1", **{"shown.seconds": "1", "option.seconds": "1"}
        )
        await eventually(lambda: running(says_id) and running(waits_id))
        await post(waits + "/move", after="")
        rows = (await browser.get(bench + "/actions")).text
        assert re.findall(rf'<a href="{bench}/actions/[0-9a-f-]+">([^<]+)</a>', rows) == ["A while", "Say it"]
        # The daemon has them in that order too
        assert order() == [waits_id, says_id]
        await post(waits + "/active", active="")
        await eventually(lambda: daemon.status_of(waits_id) is None)
        await post(waits + "/delete")
        assert order() == [says_id]
        assert its_own() == (1, 0) and running(bench_id) and running(says_id)

        # Through the API the same
        users = web.state.users
        headers = {"Authorization": f"Bearer {users.add_api_key(users.all()[0].id, 'tests')[0]}"}
        new = {"kind": "action", "module": "wait", "parent_id": bench_id, "options": {"seconds": 1}}
        made = (await browser.post("/api/v1/devices", json=new, headers=headers)).json()
        on = await browser.patch(f"/api/v1/devices/{made['id']}", json={"enabled": True}, headers=headers)
        assert on.status_code == 200
        await eventually(lambda: running(made["id"]))
        moved = await browser.post(f"/api/v1/devices/{made['id']}/move", json={"after": None}, headers=headers)
        assert moved.status_code == 200
        assert order() == [made["id"], says_id]
        assert (await browser.delete(f"/api/v1/devices/{made['id']}", headers=headers)).status_code == 204
        await eventually(lambda: daemon.status_of(made["id"]) is None)
        assert its_own() == (1, 0) and running(bench_id)

        # What they do when asked for again is the Input's own setting: taken up as any of its settings is
        await post(bench + "/actions/again", again="start_over")
        await eventually(lambda: its_own() == (2, 1) and running(bench_id) and running(says_id))
    await line.close()
