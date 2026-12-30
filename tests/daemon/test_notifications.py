# The fixtures of other files are used by name
# ruff: noqa: F811
"""The running daemon tells users of problems and sends what Actions want sent, to a server that's played here."""

import json
import threading
import time

import pytest

from mycodo.daemon import notifying
from mycodo.daemon.api import create_app
from mycodo.daemon.daemon import Daemon
from mycodo.services.notifications import NotificationService

from ..helpers import eventually
from .played_servers import PlayedNtfy
from .test_builtin_actions import builtin, made  # noqa: F401
from .test_outputs import running

pytestmark = pytest.mark.anyio


@pytest.fixture
def ntfy():
    played = PlayedNtfy()
    yield played
    played.close()


@pytest.fixture
def service(database, ntfy, monkeypatch):
    for name, seconds in (("HOLD", 0.2), ("GATHER", 0.1), ("TICK", 0.02), ("SETTLED", 0.3), ("TOGETHER", 0.1)):
        monkeypatch.setattr(notifying, name, seconds)
    service = NotificationService(database)
    service.save({"problems": True, "after_others": 0, "ntfy": True, "ntfy_topic": "abc", "ntfy_server": ntfy.url})
    return service


@pytest.fixture
async def started(database, registry, store, tmp_path, service):
    """Starts a daemon, and another one after it."""
    made = []

    async def start():
        daemon = Daemon(database, registry, store, write_interval=0.02, running_file=tmp_path / "running")
        await daemon.start()
        made.append(daemon)
        return daemon

    yield start
    for daemon in made:
        if not daemon._stopped:
            await daemon.stop()


def titles(ntfy):
    return [one["title"] for one in ntfy.got]


async def test_a_sensor_that_fails_and_works_again(started, devices, registry, ntfy, tmp_path):
    probe = registry.find("input", "probe").cls
    device = devices.update(devices.add("input", "probe", name="Tent probe").id, enabled=True)
    daemon = await started()
    await running(daemon, device)
    probe.fail_measure = ValueError("No answer")
    await eventually(lambda: titles(ntfy) == ["Tent probe has a problem"])
    assert "No answer" in ntfy.got[0]["message"]
    # Known by the next daemon, which tells that it's over. One that stops before it has read the server's answer
    # doesn't know that the message arrived, and the next one sends it again.
    await eventually(lambda: not daemon.notifier._queue)
    await daemon.stop()
    assert device.id in json.loads((tmp_path / "notifications.json").read_text())["problems"]
    probe.fail_measure = None
    await started()
    await eventually(lambda: titles(ntfy)[1:] == ["Tent probe is all right again"])


async def test_one_that_cant_be_started_and_is_deactivated(started, devices, registry, service, ntfy):
    registry.find("input", "probe").cls.fail_setup = True
    device = devices.update(devices.add("input", "probe", name="Tent probe").id, enabled=True)
    daemon = await started()
    await eventually(lambda: titles(ntfy) == ["Tent probe has a problem"])
    devices.update(device.id, enabled=False)
    await daemon.reload(device.id)
    await eventually(lambda: daemon.notifier._problems == {})
    assert len(ntfy.got) == 1


async def test_an_action_sends_a_message(started, devices, builtin, ntfy):
    dose = made(devices, "function", "run_actions", "Dose")
    made(devices, "action", "message", "Tell me", dose, title="{name} is done", text="At {time}")
    daemon = await started()
    await running(daemon, dose)
    await daemon.command(dose.id, "run_now", {}, by="kyle")
    await eventually(lambda: titles(ntfy) == ["Dose is done"])
    assert ntfy.got[0]["message"].startswith("At 20")
    await eventually(lambda: "Tell me: To be sent by ntfy" in str(daemon.device_log.lines(dose.id)))


async def test_the_daemons_own_api(started, service, ntfy):
    import httpx

    daemon = await started()
    app = httpx.ASGITransport(create_app(daemon))
    async with httpx.AsyncClient(transport=app, base_url="http://daemon") as api:
        assert (await api.post("/notifications/test/ntfy")).status_code == 200
        assert titles(ntfy) == ["A test"]
        ntfy.answer = (403, {}, {})
        refused = await api.post("/notifications/test/ntfy")
        assert refused.status_code == 502 and "this topic can't be sent to" in refused.json()["error"]
        assert (await api.post("/notifications/test/pigeon")).status_code == 502
        assert (await api.get("/notifications")).json()["ntfy"]["last_sent"]
        # Settings that were changed are taken up at once
        service.save({"name": "Greenhouse"})
        await api.post("/notifications")
        ntfy.answer = None
        assert (await api.post("/notifications/test/ntfy")).status_code == 200
        assert titles(ntfy)[-1] == "Greenhouse: A test"


async def test_a_disk_that_hangs_doesnt_hold_up_the_stop(started, devices, registry, monkeypatch):
    """The outputs come first: what's still to be sent is written after them, and not waited for forever."""
    monkeypatch.setattr(notifying, "FILE_TIMEOUT", 0.3)
    device = devices.update(devices.add("input", "probe", name="Tent probe").id, enabled=True)
    daemon = await started()
    await running(daemon, device)
    let_go, asked = threading.Event(), []

    def hangs(text, number):
        asked.append(dict(daemon._runners))
        let_go.wait(20)

    daemon.notifier._write_file = hangs
    try:
        began = time.monotonic()
        await daemon.stop()
        assert time.monotonic() - began < 5
        # Written once nothing runs any more
        assert asked == [{}]
    finally:
        let_go.set()


async def test_a_fault_in_it_stops_neither_the_start_nor_the_stop(started, devices, monkeypatch, caplog):
    device = devices.update(devices.add("input", "probe", name="Tent probe").id, enabled=True)

    def broken(*given, **more):
        raise RuntimeError("a mistake")

    monkeypatch.setattr(notifying.Notifier, "_restore", broken)
    monkeypatch.setattr(notifying.Notifier, "_write_file", broken)
    monkeypatch.setattr(notifying.Notifier, "look", broken)
    daemon = await started()
    await running(daemon, device)
    await daemon.stop()
    assert "a mistake" in caplog.text and daemon._runners == {}
