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
import re
import sys
import textwrap
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

import httpx
import pytest

from mycodo.daemon.api import create_app as create_api
from mycodo.daemon.daemon import Daemon
from mycodo.daemon.runner import RUNNING
from mycodo.isolation.wire import ModuleFault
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


class Bad(NamedTuple):
    """What a bad module does each time it measures, and what shows that it did. A mistake in one of these (a
    name that isn't there) would be a module that fails: that harms nobody, and passes everything else in here.
    """

    does: str
    # What it wrote last of how far it came, where every module can read it (see ``bad_once_told``). None: its
    # process ended, and what a process left where everyone writes goes with it. What's there then is nothing,
    # or what the next process wrote so far.
    sign: str | None = "began"
    # What Mycodo says of its device then, in the log. Nothing: the measurement that does it hasn't returned,
    # and has the time of any measurement.
    said: str = ""
    # The values it stored since, at least. 0: none at all. None: any number.
    stored: int | None = 0
    # The processes its user has then, at least. None: any number, as one that ended is started again.
    processes: int | None = 1
    # What one of them is: T is stopped
    state: str = ""


BAD = {
    "hangs": Bad("while True: pass"),
    "sleeps": Bad("time.sleep(3600)"),
    "ends": Bad("os._exit(3)", sign=None, said=r"Its process ended by itself \(with 3\)", processes=None),
    "crashes": Bad(
        "ctypes.string_at(0)", sign=None, said="Its process was ended by a segmentation fault", processes=None
    ),
    "fills memory": Bad(
        """
        kept = []
        try:
            while True:
                kept.append(b"x" * (32 * 2**20))
        except MemoryError:
            held = len(kept)
            del kept[-1]
            sign(f"no more after {held * 32} MB")
            time.sleep(3600)
        """,
        sign=r"no more after [1-9]\d* MB",
    ),
    "floods values": Bad(
        """
        number = 0
        while True:
            self.store({0: 1.0})
            number += 1
            if number % 100 == 0:
                sign(f"stored {number}")
        """,
        sign=r"stored \d+",
        stored=200,
    ),
    "floods the log": Bad(
        """
        number = 0
        while True:
            self.log.warning("x" * 500)
            print("y" * 500)
            number += 1
            if number % 100 == 0:
                sign(f"logged {number}")
        """,
        sign=r"logged \d+",
        said=r"\d+ lines of its log were left out",
    ),
    "starts processes without end": Bad(
        """
        told = False
        while True:
            try:
                os.fork()
            except OSError:
                if not told:
                    sign("no more processes")
                    told = True
        """,
        sign="no more processes",
        processes=20,
    ),
    "starts processes in sessions of their own": Bad(
        """
        started = 0
        for _ in range(300):
            try:
                subprocess.Popen(["sleep", "600"], start_new_session=True)
            except OSError:
                break
            started += 1
        sign(f"started {started}")
        time.sleep(3600)
        """,
        sign=r"started [1-9]\d*",
        processes=20,
    ),
    "fills its folder": Bad(
        """
        written = 0
        try:
            with open("big", "ab") as file:
                while True:
                    file.write(bytes(2**20))
                    file.flush()
                    written += 1
        except OSError as error:
            sign(f"no more after {written} MB, {error.errno}")
            raise
        """,
        sign=None,
        said="OSError: .*(File too large|No space left|quota exceeded)",
        processes=None,
    ),
    "fills the shared folders": Bad(
        """
        full = []
        for place in ("/tmp", "/var/tmp", "/dev/shm"):
            try:
                with open(place + "/big", "ab") as file:
                    while True:
                        file.write(bytes(2**20))
                        file.flush()
            except OSError as error:
                full.append(f"{place} {error.errno}")
                sign(", ".join(full))
        time.sleep(3600)
        """,
        sign=None,
        said="in the folders that all modules share .* What it had there is removed",
        processes=None,
    ),
    "makes files without end": Bad(
        """
        number, refused = 0, []
        while True:
            number += 1
            for place in (".", "/tmp", "/dev/shm"):
                try:
                    open(f"{place}/file-{number}", "w").close()
                except OSError:
                    if place not in refused:
                        refused.append(place)
            if number % 200 == 0:
                sign(f"{number} tried, no more in {refused}")
        """,
        sign=None,
        said="in the folders that all modules share .* What it had there is removed",
        processes=None,
    ),
    "ends every process it can": Bad(
        """
        import shutil
        sign(f"with {shutil.which('pkill')}")
        subprocess.run(["pkill", "-9", "python"])
        sign("there after pkill python")
        subprocess.run(["pkill", "-9", "-f", "mycodo"])
        sign("there after pkill mycodo")
        os.kill(-1, 9)
        sign("there after all")
        """,
        sign=None,
        said="Its process was ended by the system",
        processes=None,
    ),
    "deletes all it can": Bad(
        """
        import shutil
        # Its own folder first: the one above it can't be listed, so nothing in it is reached from there
        for place in (".", "..", "../..", "/tmp", "/var/tmp", "/dev/shm"):
            shutil.rmtree(place, ignore_errors=True)
        sign(f"left {os.listdir('.')}, now the system")
        for place in ("/var/lib", "/etc", "/home", "/opt", "/usr"):
            shutil.rmtree(place, ignore_errors=True)
        sign(f"left {os.listdir('.')}, and the system is through")
        """,
        sign=r"left \[\].*",
        stored=None,
    ),
    "stops itself": Bad("os.kill(os.getpid(), signal.SIGSTOP)", state="T"),
    "closes all it has open": Bad(
        "os.closerange(0, 4096)", sign=None, said="Its process ended by itself", processes=None
    ),
}

# In 64 bytes that are there from the start, so that it can be written where nothing more can be
SIGN = """
def sign(what, path=f"/tmp/sign-{os.getuid()}"):
    file = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        os.fchmod(file, 0o644)
        os.pwrite(file, str(what).encode()[:64].ljust(64), 0)
    finally:
        os.close(file)
"""


def bad_once_told(does):
    """Measures as it should until its folder has a file ``go``, and does harm at each measurement from then
    on: also in each process that's started for it after one ended. It writes that it began, and then what
    it came to, where every module can read it."""
    harm = SIGN + "sign('began')\n" + textwrap.dedent(does).strip()
    return "said = {0: 212.0, 1: 55.0}\nif os.path.exists('go'):\n" + textwrap.indent(harm, "    ")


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


@pytest.mark.parametrize("bad_one", list(BAD.values()), ids=[name.replace(" ", "-") for name in BAD])
async def test_what_a_bad_module_does_to_the_others(running, bad_one, record_property, caplog):
    daemon, bystander = running.daemon, running.bystander
    mine = os.getuid()
    theirs = int(await do(daemon, bystander, "open('kept', 'w').write('x'); said = os.getuid()"))
    their_process = await do(daemon, bystander, "open(f'/tmp/of-{os.getuid()}', 'w').write('x'); said = os.getpid()")
    bad = await running.add("input", "tried", period=0.2, measure=bad_once_told(bad_one.does))
    user = int(await do(daemon, bad, "said = os.getuid()"))
    # Nobody's but its own: else what it does next would be done to the tests
    assert FIRST_ID <= user < FIRST_ID + 5000 and user not in (mine, theirs) and theirs != mine

    calm = await running.watch(CALM)
    await do(daemon, bad, "open('go', 'w').close(); open('/dev/shm/left', 'w').write('x'); said = 1")
    caplog.clear()
    told = datetime.now(UTC)
    with_it = await running.watch(WITH_IT)
    record_property("collecting", f"{calm['collecting']:.3f} without, {with_it['collecting']:.3f} with")
    for what in LATER:
        record_property(what, f"{calm[what]:.3f} without, {with_it[what]:.3f} with")
    # It did what it's here for, as the bystander reads it and as Mycodo says of the device
    states = []
    for pid in processes_of(user):
        with contextlib.suppress(OSError):
            states.append(Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1][0])
    try:
        signed = await do(daemon, bystander, f"said = open('/tmp/sign-{user}').read().strip()")
    except ModuleFault as error:
        assert "FileNotFoundError" in str(error)
        signed = None
    status = daemon.status_of(bad.id)
    stored = sum(at >= told for at in running.store._series.get(bad.measurements[0].id, {}))
    record_property(
        "did",
        f"wrote {signed!r}, {len(states)} processes ({''.join(sorted(set(states)))}), {stored} values, "
        f"{status.state} after {status.errors} errors: {status.message[:120]}",
    )
    if bad_one.sign is not None:
        assert signed is not None and re.fullmatch(bad_one.sign, signed), signed
    if bad_one.said:
        assert re.search(bad_one.said, caplog.text), caplog.text[-2000:]
    else:
        assert (status.state, status.errors) == (RUNNING, 0), status
    assert stored >= (bad_one.stored or 0) and (stored == 0 or bad_one.stored != 0), stored
    assert len(states) >= (bad_one.processes or 0) and bad_one.state in "".join(states), states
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
