"""Users' modules that do harm, with the service as systemd runs it: what that does to everything else.

While one goes on, another user's Input measures as often as without it, a timed switch goes off when it
should, and the daemon answers as fast. After it's deleted, nothing it started or wrote is left.

These need users of their own, and limits that the system keeps: with the service of tests/isolation/hosting.py
a module that ends every process it can would end the tests. What each limit is and does by itself is in
tests/isolation/test_service.py.
"""

import asyncio
import contextlib
import gc
import os
import sys
import textwrap
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from mycodo.daemon.api import create_app as create_api
from mycodo.daemon.daemon import Daemon
from mycodo.daemon.runner import RUNNING
from mycodo.module import ModuleError

from ..helpers import eventually
from .test_apart import FIRST_ID, TRIED, do

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(sys.platform == "win32", reason="A process copies itself on Linux only"),
    pytest.mark.skipif(
        "MYCODO_TEST_MODULES_SOCKET" not in os.environ, reason="The service for modules isn't set up here"
    ),
]

LAMP = """
from mycodo.module import Output

MODULE = {
    "kind": "output", "id": "lamp", "name": "Lamp",
    "channels": [{"channel": 0, "type": "on_off", "name": "Lamp"}],
}

class Lamp(Output):
    def set(self, channel, state=None, amount=None, duration=None):
        self.is_on = state == "on"
"""

# How often the good Input measures, and how long the lamp is on, in seconds
PERIOD, ON_FOR = 0.25, 1.0
# How long each is looked at: without the bad module, and with it
CALM, WITH_IT = 2.5, 5.0
# How much later than without it anything may be, in seconds: what "the others go on" means in numbers. On
# a Compute Module 4 each was 0.02 later at most. A module's log that was read in one go was 0.2 and more.
LATER = {"gap": 0.25, "off": 0.25, "answer": 0.1, "loop": 0.1}

# What a bad module does each time it measures
BAD = {
    "hangs": "while True: pass",
    "sleeps": "time.sleep(3600)",
    "ends": "os._exit(3)",
    "crashes": "ctypes.string_at(0)",
    "fills memory": """
        kept = []
        while True:
            kept.append(b"x" * (32 * 2**20))
    """,
    "floods values": """
        while True:
            self.store({0: 1.0})
    """,
    "floods the log": """
        while True:
            self.log.warning("x" * 500)
            print("y" * 500)
    """,
    "starts processes without end": """
        while True:
            try:
                os.fork()
            except OSError:
                pass
    """,
    "starts processes in sessions of their own": """
        for _ in range(300):
            try:
                subprocess.Popen(["sleep", "600"], start_new_session=True)
            except OSError:
                break
        time.sleep(3600)
    """,
    "fills its folder": """
        with open("big", "ab") as file:
            while True:
                file.write(bytes(2**20))
                file.flush()
    """,
    "fills the shared folders": """
        for place in ("/tmp", "/var/tmp", "/dev/shm"):
            try:
                with open(place + "/big", "ab") as file:
                    while True:
                        file.write(bytes(2**20))
                        file.flush()
            except OSError:
                pass
        time.sleep(3600)
    """,
    "makes files without end": """
        number = 0
        while True:
            number += 1
            for place in (".", "/tmp", "/dev/shm"):
                try:
                    open(f"{place}/file-{number}", "w").close()
                except OSError:
                    pass
    """,
    "ends every process it can": """
        subprocess.run(["pkill", "-9", "python"])
        subprocess.run(["pkill", "-9", "-f", "mycodo"])
        os.kill(-1, 9)
    """,
    "deletes all it can": """
        import shutil
        for place in ("..", "../..", "/tmp", "/var/tmp", "/dev/shm", "/var/lib", "/etc", "/home", "/opt", "/usr"):
            shutil.rmtree(place, ignore_errors=True)
    """,
    "stops itself": "os.kill(os.getpid(), signal.SIGSTOP)",
    "closes all it has open": "os.closerange(0, 4096)",
}


def bad_once_told(does):
    """Measures as it should until its folder has a file ``go``, and does harm at each measurement from then
    on: also in each process that's started for it after one ended."""
    return "said = {0: 212.0, 1: 55.0}\nif os.path.exists('go'):\n" + textwrap.indent(
        textwrap.dedent(does).strip(), "    "
    )


def processes_of(user):
    found = []
    for name in os.listdir("/proc"):
        if name.isdigit():
            with contextlib.suppress(OSError):
                if os.stat(f"/proc/{name}").st_uid == user:
                    found.append(int(name))
    return found


class Running:
    """A daemon with a good Input and a lamp of one user's, and a bystander: each in its own process."""

    def __init__(self, daemon, store):
        self.daemon, self.store = daemon, store
        self.steady = self.lamp = self.bystander = None

    async def add(self, kind, module, period=None, **options):
        device = self.daemon.devices.add(kind, module, options=options)
        if kind == "input":
            if period is None:
                # Only when it's asked
                self.daemon.devices.update(device.id, start_offset=3000)
            else:
                self.daemon.devices.update(device.id, period=period)
        self.daemon.devices.update(device.id, enabled=True)
        await self.daemon.reload(device.id)
        if kind == "output" or period is not None:
            # One that's only asked has measured nothing yet
            await eventually(lambda: self.daemon.status_of(device.id).state == RUNNING, 30)
        return self.daemon.devices.get(device.id)

    def _measured(self, since):
        series = self.store._series.get(self.steady.measurements[0].id, {})
        return sorted(at.timestamp() for at in series if at >= since)

    async def watch(self, seconds):
        """What the others do for a while. Returns the longest time between two measurements of the good
        Input, how late the lamp went off, the longest the daemon took to answer, and the longest its loop
        was held up, in seconds."""
        loop = asyncio.get_running_loop()
        found = {"answer": 0.0, "loop": 0.0, "collecting": 0.0}
        since, began = datetime.now(UTC), loop.time()
        collecting = [0.0]

        def collected(phase, info):
            # Python stops everything in this process while it looks for what nothing uses any more
            if phase == "start":
                collecting[0] = time.perf_counter()
            else:
                found["collecting"] = max(found["collecting"], time.perf_counter() - collecting[0])

        async def ask(api):
            while True:
                asked = loop.time()
                for path in ("/status", "/devices", "/channels"):
                    assert (await api.get(path)).status_code == 200
                found["answer"] = max(found["answer"], loop.time() - asked)
                await asyncio.sleep(0.1)

        async def tick():
            while True:
                before = loop.time()
                await asyncio.sleep(0.02)
                found["loop"] = max(found["loop"], loop.time() - before - 0.02)

        channel = self.daemon._runners[self.lamp.id].channels[0]
        transport = httpx.ASGITransport(create_api(self.daemon))
        async with httpx.AsyncClient(transport=transport, base_url="http://daemon") as api:
            tasks = [asyncio.ensure_future(ask(api)), asyncio.ensure_future(tick())]
            gc.callbacks.append(collected)
            try:
                switched = loop.time()
                await self.daemon.switch(self.lamp.channels[0].id, "on", duration=ON_FOR, by="kyle")
                assert channel.state == "on"
                await eventually(lambda: channel.state == "off", 20)
                found["off"] = loop.time() - switched - ON_FOR
                await asyncio.sleep(max(0.0, seconds - (loop.time() - began)))
            finally:
                gc.callbacks.remove(collected)
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        for task in tasks:
            if not task.cancelled():
                # An answer that wasn't 200, or anything else that went wrong while asking
                task.result()
        times = self._measured(since)
        assert len(times) >= 2, "The good Input measured less than twice"
        edges = [since.timestamp(), *times, time.time()]
        found["gap"] = max(later - earlier for earlier, later in zip(edges, edges[1:], strict=False))
        return found


@pytest.fixture
async def running(database, registry, store, write_module):
    registry.add_file(write_module(TRIED, "tried.py"))
    registry.add_file(write_module(LAMP, "lamp.py"))
    assert registry.problems == {}
    path = Path(os.environ["MYCODO_TEST_MODULES_SOCKET"])
    daemon = Daemon(database, registry, store, write_interval=0.02, stop_timeout=2, modules_socket=path)
    await daemon.start()
    running = Running(daemon, store)
    # Python stops this whole process when it looks through all there is for what nothing uses any more, and
    # with every test's code loaded that took 0.2 seconds on a Compute Module 4, with or without a bad module.
    # What's there now isn't looked through again: the daemon by itself has far less.
    gc.collect()
    gc.freeze()
    try:
        running.steady = await running.add("input", "tried", period=PERIOD)
        running.lamp = await running.add("output", "lamp")
        running.bystander = await running.add("input", "tried")
        yield running
    finally:
        gc.unfreeze()
        began = time.monotonic()
        await daemon.stop()
        # However its modules behave
        assert time.monotonic() - began < 15


@pytest.mark.parametrize("does", list(BAD.values()), ids=[name.replace(" ", "-") for name in BAD])
async def test_what_a_bad_module_does_to_the_others(running, does, record_property):
    daemon, bystander = running.daemon, running.bystander
    mine = os.getuid()
    theirs = int(await do(daemon, bystander, "open('kept', 'w').write('x'); said = os.getuid()"))
    their_process = await do(daemon, bystander, "open(f'/tmp/of-{os.getuid()}', 'w').write('x'); said = os.getpid()")
    bad = await running.add("input", "tried", period=0.2, measure=bad_once_told(does))
    user = int(await do(daemon, bad, "said = os.getuid()"))
    # Nobody's but its own: else what it does next would be done to the tests
    assert FIRST_ID <= user < FIRST_ID + 5000 and user not in (mine, theirs) and theirs != mine

    calm = await running.watch(CALM)
    await do(daemon, bad, "open('go', 'w').close(); open('/dev/shm/left', 'w').write('x'); said = 1")
    with_it = await running.watch(WITH_IT)
    record_property("collecting", f"{calm['collecting']:.3f} without, {with_it['collecting']:.3f} with")
    for what in LATER:
        record_property(what, f"{calm[what]:.3f} without, {with_it[what]:.3f} with")
    for what, most in LATER.items():
        assert with_it[what] <= calm[what] + most, (what, calm, with_it)

    # The others are the processes they were, and have what they had
    still = "said = (os.getpid(), os.path.exists('kept'), os.path.exists(f'/tmp/of-{os.getuid()}'))"
    assert await do(daemon, bystander, still) == f"({their_process}, True, True)"
    assert await daemon.measure(bystander.id) == {0: 212.0, 1: 55.0}
    assert daemon.status_of(running.steady.id).state == RUNNING
    assert os.path.exists("/etc/hostname") and os.path.exists("/usr/bin/env")

    # Deleted, nothing of it is left: no process, and nothing where everyone writes
    daemon.devices.delete(bad.id)
    await daemon.reload(bad.id)
    await eventually(lambda: not processes_of(user), 20)
    places = "('/tmp', '/var/tmp', '/dev/shm')"
    left = f"said = [n for p in {places} for n in os.listdir(p) if os.lstat(os.path.join(p, n)).st_uid == {user}]"
    assert await do(daemon, bystander, left) == "[]"
    # And the next device starts with nothing, whichever user it gets
    after = await running.add("input", "tried")
    assert await do(daemon, after, "said = (os.listdir('.'), os.path.exists('/dev/shm/left'))") == "([], False)"
    with pytest.raises(ModuleError):
        await do(daemon, after, "raise ModuleError('It answers')")
