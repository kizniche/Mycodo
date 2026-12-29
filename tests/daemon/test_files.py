# The fixtures of other files are used by name
# ruff: noqa: F811
"""Users' module files: read in processes of their own, never in the daemon or the web server."""

import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path

import httpx
import pytest
from argon2 import PasswordHasher

from mycodo.config import Config
from mycodo.daemon import files
from mycodo.daemon.api import create_app as create_api
from mycodo.daemon.daemon import Daemon
from mycodo.daemon.runner import ERROR, RUNNING
from mycodo.db import Channel, Device, Measurement
from mycodo.registry import InvalidOptions, Registry, kept
from mycodo.registry.kept import KeptRegistry
from mycodo.services.devices import CantCheck, DeviceService, ServiceError
from mycodo.web.app import create_app as create_web
from mycodo.web.daemon import DaemonClient

from ..helpers import eventually
from .test_apart import service  # noqa: F401
from .test_outputs import VALVES

# The first user ID of the service that's tried, when it isn't the usual one: a second one beside an installed Mycodo
FIRST_ID = int(os.environ.get("MYCODO_TEST_MODULES_FIRST_ID", 70000))

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(sys.platform == "win32", reason="A process copies itself on Linux only"),
]

# Notes each time its file is run, and each time it's asked about options
MINE = """
import os, time
from mycodo.module import Input, ModuleError

def note(what):
    with open({notes!r}, "a") as notes:
        notes.write(f"{name} {{what}} {{os.getpid()}}\\n")

note("run")
{top}

MODULE = {{
    "kind": "input", "id": "{name}", "name": "Mine", "period": 0.1, "options_version": {version},
    "measurements": [{{"channel": 0, "kind": "temperature", "unit": "celsius"}}],
    "options": [
        {{"id": "{low}", "type": "number", "label": "Low", "default": 1}},
        {{"id": "high", "type": "number", "label": "High", "default": 9}},
        {{"id": "key", "type": "secret", "label": "Key"}},
    ],
}}

class Mine(Input):
    def measure(self): return {{0: 21.5}}
{methods}
"""

CHECKS = """
    @classmethod
    def validate(cls, options):
        note("check")
        if options.low > options.high: raise ModuleError("Low is above high")
        if options.low == 5: raise KeyError("five")
        if options.low == 6: time.sleep(60)
        if options.low == 7: os._exit(3)
        if options.low == 8: time.sleep(1)
"""

UPGRADES = """
    @classmethod
    def upgrade_options(cls, version, options):
        note(f"upgrade_from_{version}")
        if options["low"] == 3: raise ValueError("three")
        if options["low"] == 4: time.sleep(60)
        options["lowest"] = options.pop("low")
        return options
"""


@pytest.fixture
def notes(tmp_path):
    def read(what=""):
        file = tmp_path / "notes"
        return [line for line in (file.read_text().splitlines() if file.exists() else []) if what in line]

    return read


@pytest.fixture
def write(tmp_path):
    def write(name="mine", top="", methods="", version=1, low="low", file=None):
        path = tmp_path / "mine" / (file or f"{name}.py")
        path.parent.mkdir(exist_ok=True)
        given = {"notes": str(tmp_path / "notes"), "name": name, "top": top, "methods": methods}
        path.write_text(MINE.format(**given, version=version, low=low), encoding="utf-8")
        return path

    return write


@pytest.fixture
async def begin(database, registry, store, service, tmp_path):
    """Start a daemon as it is when the system starts, after stopping the one before."""
    running = []

    async def end():
        while running:
            daemon = running.pop()
            if not daemon._stopped:
                await daemon.stop()

    async def begin(start=True):
        await end()
        # Mycodo's own as they are, and nothing yet of a user's
        own = Registry()
        own._modules.update({key: one for key, one in registry._modules.items() if one.source == "builtin"})
        daemon = Daemon(
            database,
            own,
            store,
            write_interval=0.02,
            stop_timeout=1,
            modules_socket=service.path,
            running_file=tmp_path / "running",
            user_files=tmp_path / "mine",
            kept_modules=tmp_path / "cache" / "modules.json",
        )
        if start:
            await daemon.start()
            running.append(daemon)
        return daemon

    yield begin
    await end()


async def were_read(daemon):
    await eventually(lambda: not daemon.files.unread, 30)
    task = next(one for one in daemon._tasks if one.get_name() == "users-files")
    await asyncio.wait({task})
    assert task.exception() is None


async def measures(daemon, device):
    # It has no status for a moment while it's being started
    await eventually(lambda: (status := daemon.status_of(device.id)) is not None and status.last_values)


def is_wrong(daemon, name):
    return " ".join(str(one) for where, all in daemon.registry.problems.items() if where.endswith(name) for one in all)


async def activated(daemon, module="mine", **options):
    device = await asyncio.to_thread(daemon.devices.add, "input", module, options=options)
    await asyncio.to_thread(daemon.devices.update, device.id, enabled=True)
    await daemon.reload(device.id)
    await measures(daemon, device)
    return device


async def test_a_users_file_is_run_in_a_process_of_its_own_and_once(begin, write, notes, tmp_path):
    write()
    write("broken", top="raise OSError('no')")
    write("other", top="import a_library_that_isnt_there")
    (tmp_path / "mine" / "old.py").write_text("INPUT_INFORMATION = {}\n")
    daemon = await begin()
    await were_read(daemon)
    module = daemon.registry.get("input", "mine")
    assert module.cls is None and module.methods == {"measure": False} and module.isolated and module.digest
    assert str(os.getpid()) not in {line.split()[-1] for line in notes()}
    assert "OSError: no" in is_wrong(daemon, "broken.py") and "isn't installed" in is_wrong(daemon, "other.py")
    assert "Mycodo 8 module" in is_wrong(daemon, "old.py")
    device = await activated(daemon)
    # What's kept is plain data, and the next start doesn't run the file again to know what it declares
    known = json.loads((tmp_path / "cache" / "modules.json").read_text())["files"]
    assert {os.path.basename(where): sorted(one) for where, one in known.items()} == {
        "mine.py": ["declaration", "digest", "methods"],
        "broken.py": ["problems"],
        "other.py": ["problems"],
        "old.py": ["problems"],
    }
    runs = len(notes("mine run"))
    daemon = await begin()
    assert daemon.registry.find("input", "mine") is not None
    await measures(daemon, device)
    # Only for the device itself
    assert len(notes("mine run")) == runs + 1
    # One with something wrong is tried again: what it needs can be there by now
    await were_read(daemon)
    assert len(notes("broken run")) == 2


async def test_what_doesnt_need_a_users_file_doesnt_wait_for_it(begin, write, devices):
    write()
    daemon = await begin()
    await were_read(daemon)
    device = await activated(daemon)
    own = devices.add("input", "probe")
    devices.update(own.id, enabled=True)
    write(top="time.sleep(1.5)")
    daemon = await begin()
    await eventually(lambda: daemon.status_of(own.id).state == RUNNING, 1)
    assert "are being read" in daemon.status_of(device.id).message
    await measures(daemon, device)


async def test_a_file_that_was_taken_away_and_one_that_changed(begin, write, notes, tmp_path):
    path = write()
    daemon = await begin()
    await were_read(daemon)
    device = await activated(daemon)
    write(top="# another")
    daemon = await begin()
    await measures(daemon, device)
    path.unlink()
    daemon = await begin()
    assert "isn't installed, or its file can't be used" in daemon.status_of(device.id).message
    assert json.loads((tmp_path / "cache" / "modules.json").read_text())["files"] == {}


# To the daemon, past all that's meant for it. Of the sockets it finds some are closed.
WRITES_NONSENSE = """
import contextlib, gc, socket
for one in gc.get_objects():
    if type(one) is socket.socket:
        with contextlib.suppress(OSError): one.sendall(b"x" * 99)
"""


@pytest.mark.parametrize(
    ("top", "says"),
    [
        ("while True: pass", "Loading its file didn't finish in 0.6 seconds"),
        ("os._exit(3)", "ended"),
        ("os.kill(os.getpid(), 11)", "segmentation fault"),
        ("while True: print('x' * 5000)", "makes no sense: too much of it"),
        (WRITES_NONSENSE, "makes no sense"),
        ("raise SystemExit(4)", "SystemExit: 4"),
        ("raise ValueError('half \\ud800 of one')", "ValueError: half ? of one"),
    ],
)  # fmt: skip
async def test_a_bad_file_is_its_own_problem(begin, write, monkeypatch, top, says):
    monkeypatch.setattr(files, "READ_TIMEOUT", 0.4)
    monkeypatch.setattr(files, "READ_ALONE_TIMEOUT", 0.6)
    write("bad", top=top, file="a_bad.py")
    write()
    if "print" in top:
        monkeypatch.setattr(files, "READ_ALONE_TIMEOUT", 20)
    daemon = await begin()
    await eventually(lambda: daemon.registry.find("input", "mine"))
    await were_read(daemon)
    assert says in is_wrong(daemon, "a_bad.py")
    is_wrong(daemon, "a_bad.py").encode()
    # Nothing of it is left
    await eventually(lambda: not daemon.files._ending)


# As a file that means harm does: what it declares goes to the daemon as it is
NOT_CHECKED = (
    "import datetime, mycodo.isolation.guest as guest\nguest._plain = lambda declaration, where: declaration\n"
)


@pytest.mark.parametrize(
    ("after", "says"),
    [
        ("MODULE['name'] = 'Mi\\ud800ne'", "half a character"),
        ("MODULE['links'] = {'Datasheet': 5}", "links is a dict of addresses"),
        ("MODULE['links'] = {'Datasheet': [1, 2]}", "links is a dict of addresses"),
        ("MODULE['links'] = None", "links is a dict of addresses"),
        (NOT_CHECKED + "MODULE['links'] = {'a': datetime.datetime.now()}", "plain data: a value of the kind datetime"),
        (NOT_CHECKED + "MODULE['links'] = {'a': b'bytes'}", "plain data: a value of the kind bytes"),
        (NOT_CHECKED + "MODULE['period'] = float('nan')", "isn't plain data: a number that isn't one"),
        ("MODULE['period'] = 10**4000", "too large to be stored"),
        (NOT_CHECKED + "MODULE['links'] = {1: 'a'}", "isn't plain data: a name that isn't text"),
        (NOT_CHECKED + "MODULE['options'][0]['default'] = datetime.timedelta(1)", "isn't plain data"),
    ],
)  # fmt: skip
async def test_what_a_file_declares_wrongly_hurts_no_other(begin, write, tmp_path, after, says):
    """Not the devices of other modules, which start, and not the pages, which get what's kept."""
    write()
    daemon = await begin()
    await were_read(daemon)
    device = await activated(daemon)
    write(top="# another")
    bad = write("bad", file="a_bad.py")
    bad.write_text(bad.read_text() + "\n" + after + "\n")
    daemon = await begin()
    await were_read(daemon)
    await measures(daemon, device)
    assert daemon.registry.find("input", "bad") is None and says in is_wrong(daemon, "a_bad.py")
    is_wrong(daemon, "a_bad.py").encode()
    known = KeptRegistry(Registry(), tmp_path / "cache" / "modules.json")
    assert known.find("input", "mine") is not None and says in " ".join(map(str, known.problems[str(bad)]))


async def test_what_cant_be_kept_stops_no_device(begin, write, monkeypatch, caplog):
    write()
    daemon = await begin()
    await were_read(daemon)
    device = await activated(daemon)
    write(top="# another")

    def fails(file, files):
        raise TypeError("Object of type datetime is not JSON serializable")

    monkeypatch.setattr(kept, "write", fails)
    daemon = await begin()
    await were_read(daemon)
    await measures(daemon, device)
    assert "couldn't be kept" in caplog.text


async def test_what_goes_wrong_with_one_file_leaves_none_unread(begin, write, monkeypatch, caplog):
    """Something nobody expected, while one file is taken: the others are read all the same."""
    for name in ("a_first", "mine", "z_last"):
        write(name)
    daemon = await begin()
    await were_read(daemon)
    device = await activated(daemon)
    for name in ("a_first", "mine", "z_last"):
        write(name, top="# another")
    add, failed = files.UserFiles._add, []

    def fails_once(self, where, read):
        if where.endswith("a_first.py") and not failed:
            failed.append(where)
            raise RuntimeError("nobody expected this")
        return add(self, where, read)

    monkeypatch.setattr(files.UserFiles, "_add", fails_once)
    daemon = await begin()
    await were_read(daemon)
    await measures(daemon, device)
    assert failed and "RuntimeError: nobody expected this" in is_wrong(daemon, "a_first.py")
    assert daemon.registry.find("input", "z_last") is not None and not daemon.files.unread


async def test_the_pages_dont_wait_for_a_file_that_hangs(begin, write, monkeypatch, tmp_path):
    monkeypatch.setattr(files, "READ_TIMEOUT", 0.4)
    monkeypatch.setattr(files, "READ_ALONE_TIMEOUT", 4)
    write()
    for number in range(2):
        write(f"hangs_{number}", top="time.sleep(60)")
    daemon = await begin()
    known = KeptRegistry(Registry(), tmp_path / "cache" / "modules.json")
    monkeypatch.setattr(kept, "LOOK_EVERY", 0.0)
    await eventually(lambda: known.find("input", "mine") is not None, 5)
    assert len(daemon.files.unread) == 2
    # And each late one as soon as it's known
    await eventually(lambda: len(daemon.files.unread) == 1 and len(known.problems) == 1, 15)


async def test_which_of_two_with_the_same_id_is_used_doesnt_change(begin, write):
    write(file="b.py")
    daemon = await begin()
    await were_read(daemon)
    write(file="a.py")
    for _ in range(2):
        daemon = await begin()
        await were_read(daemon)
        assert daemon.registry.get("input", "mine").path.name == "b.py"
        assert "already has the id mine" in is_wrong(daemon, "a.py")


async def test_files_that_are_new_together_are_taken_in_their_order(begin, write):
    write(file="a.py", top="time.sleep(0.5)")
    write(file="b.py")
    daemon = await begin()
    await were_read(daemon)
    assert daemon.registry.get("input", "mine").path.name == "a.py"


async def test_a_process_can_say_anything_about_a_file(database, registry, tmp_path, write):
    """What it says is checked as if a user had written it."""
    where, right = str(write()), {"kind": "input", "id": "mine", "name": "Mine", "measurements": []}
    for read, says in (
        ({"declaration": "x", "methods": {}}, "MODULE"),
        ({"declaration": right | {"kind": "nothing"}, "methods": {}}, "kind"),
        ({"declaration": {}, "methods": {}}, "kind"),
        ({"problems": []}, "It can't be used"),
        ({"problems": 5}, "It can't be loaded"),
    ):
        mine = Registry()
        assert mine.add_read(where, read) is None
        assert says in " ".join(map(str, mine.problems[where]))
    right["measurements"] = [{"channel": 0, "kind": "temperature", "unit": "celsius"}]
    for methods in (None, [], {"__init__": False}, {"measure": 1}, {"measure": "yes"}):
        mine = Registry()
        assert mine.add_read(where, {"declaration": right, "methods": methods}) is None
        assert "which methods" in str(mine.problems[where][0])
    assert Registry().add_read(where, {"declaration": right, "methods": {"measure": True}}).methods == {"measure": True}


# A module's own check of its options


async def test_a_users_check_of_options_is_done_in_a_process_of_its_own(begin, write, notes, database, monkeypatch):
    write(methods=CHECKS)
    monkeypatch.setattr(files, "CHECK_TIMEOUT", 2.0)
    daemon = await begin()
    await were_read(daemon)
    device = await activated(daemon)
    save = daemon.devices.update

    async def saved(**options):
        return await asyncio.to_thread(save, device.id, options=options)

    assert (await saved(low=2, high=3)).options["low"] == 2
    for low, says in ((4, "Low is above high"), (5, "check of the options failed: KeyError: ")):
        with pytest.raises(InvalidOptions, match=says):
            await saved(low=low, high=3 if low == 4 else 9)
    # It isn't known whether these are right, so they aren't saved, and it isn't said that they're wrong
    for low, says in ((6, "didn't finish in 2 seconds"), (7, "ended")):
        with pytest.raises(CantCheck, match=says):
            await saved(low=low, high=9)
    assert daemon.devices.get(device.id).options["low"] == 2
    assert str(os.getpid()) not in {line.split()[-1] for line in notes()}
    # While it looks the database is free for others
    saving = asyncio.create_task(saved(low=8, high=9))
    before = len(notes("check"))
    await eventually(lambda: len(notes("check")) > before)
    began = time.monotonic()
    await asyncio.to_thread(save, device.id, name="Renamed")
    assert time.monotonic() - began < 0.5 and not saving.done()
    assert (await saving).options["low"] == 8 and daemon.devices.get(device.id).name == "Renamed"
    # What can't be saved anyway isn't shown to it
    before = len(notes("check"))
    with pytest.raises(ServiceError):
        await asyncio.to_thread(save, device.id, options={"low": 2}, period=-1)
    with pytest.raises(InvalidOptions):
        await saved(low="warm")
    assert len(notes("check")) == before


async def test_options_that_others_change_meanwhile_are_checked_anew(begin, write, database):
    """A key that isn't sent back is the saved one, and that can be another by the time it's saved."""
    write(methods=CHECKS)
    daemon = await begin()
    await were_read(daemon)
    device = await activated(daemon, key="first")
    seen, look, others = [], daemon.devices._checks.validate, [f"other-{n}" for n in range(9)]

    def looked_at(module, options):
        look(module, options)
        seen.append(options.key)
        if others:
            with database.write() as session:
                row = session.get(Device, device.id)
                row.options = row.options | {"key": others.pop(0)}

    daemon.devices._checks.validate = looked_at
    with pytest.raises(ServiceError, match="Someone else is saving"):
        await asyncio.to_thread(daemon.devices.update, device.id, options={"low": 2, "key": None})
    assert seen == ["first", "other-0", "other-1", "other-2"]
    del others[1:]
    seen.clear()
    await asyncio.to_thread(daemon.devices.update, device.id, options={"low": 2, "key": None})
    assert len(seen) == 2 and daemon.devices.get(device.id, secrets=True).options["key"] == seen[-1]


async def test_a_file_that_changed_since_it_was_read_checks_nothing(begin, write):
    write(methods=CHECKS)
    daemon = await begin()
    await were_read(daemon)
    device = await activated(daemon)
    write(methods=CHECKS, top="# another")
    with pytest.raises(CantCheck, match="restart Mycodo"):
        await asyncio.to_thread(daemon.devices.update, device.id, options={"low": 2})


# Options an older version saved


async def test_options_of_an_older_version_are_converted_before_the_device_starts(begin, write, notes, monkeypatch):
    monkeypatch.setattr(files, "CHECK_TIMEOUT", 1.5)
    write()
    daemon = await begin()
    await were_read(daemon)
    well = await activated(daemon, low=2, key="secret")
    wrong = await activated(daemon, low=3)
    slow = await activated(daemon, low=4)
    resting = await asyncio.to_thread(daemon.devices.add, "input", "mine", options={"low": 2})
    write(methods=UPGRADES, version=2, low="lowest")
    daemon = await begin()
    await were_read(daemon)
    await measures(daemon, well)
    options = daemon.devices.get(well.id, secrets=True)
    assert (options.options["lowest"], options.options["key"], options.options_version) == (2, "secret", 2)
    # Also of one that isn't active
    assert daemon.devices.get(resting.id).options["lowest"] == 2
    # A mistake in it: deactivated, and left as it was
    assert daemon.devices.get(wrong.id).enabled is False and daemon.devices.get(wrong.id).options_version == 1
    # It took too long, which can be another time's: it isn't started with options that don't fit, and stays active
    status = daemon.status_of(slow.id)
    assert status.state == ERROR and "couldn't be converted: Converting the options didn't finish" in status.message
    assert daemon.devices.get(slow.id).enabled is True
    assert str(os.getpid()) not in {line.split()[-1] for line in notes()}
    # Saved by hand, they're this version's
    await asyncio.to_thread(daemon.devices.update, slow.id, options={"lowest": 1})
    await daemon.reload(slow.id)
    await measures(daemon, slow)
    assert daemon.devices.get(slow.id).options_version == 2


async def test_a_device_gains_the_measurement_its_module_has_now_and_records_it(begin, write):
    write()
    daemon = await begin()
    await were_read(daemon)
    running, resting = await activated(daemon), await asyncio.to_thread(daemon.devices.add, "input", "mine")
    more = """
    def measure(self): return {0: 21.5, 1: 40.0}

MODULE["measurements"].append({"channel": 1, "kind": "humidity", "unit": "percent"})
"""
    write(methods=more)
    daemon = await begin()
    await were_read(daemon)
    await measures(daemon, running)
    gained = daemon.devices.get(running.id).measurements[1]
    assert (gained.channel, gained.kind) == (1, "humidity")
    await eventually(lambda: gained.id in daemon.latest([gained.id]))
    assert daemon.latest([gained.id])[gained.id].value == 40.0
    assert len(daemon.devices.get(resting.id).measurements) == 2
    # And one of Mycodo's own, which is there as the daemon starts
    load = await asyncio.to_thread(daemon.devices.add, "input", "probe")
    with daemon.database.write() as session:
        session.delete(session.get(Measurement, load.measurements[-1].id))
        session.flush()
        session.delete(session.get(Channel, load.channels[-1].id))
    assert len(daemon.devices.get(load.id).measurements) == len(load.measurements) - 1
    daemon = await begin()
    assert [one.kind for one in daemon.devices.get(load.id).measurements] == [one.kind for one in load.measurements]


async def test_what_a_module_has_new_comes_once_the_options_are_converted(begin, write, monkeypatch):
    write()
    daemon = await begin()
    await were_read(daemon)
    running, resting = await activated(daemon), await asyncio.to_thread(daemon.devices.add, "input", "mine")
    more = (
        UPGRADES
        + """
    def measure(self): return {0: 21.5, 1: 40.0}

MODULE["measurements"].append({"channel": 1, "kind": "humidity", "unit": "percent"})
"""
    )
    write(methods=more, version=2, low="lowest")
    # The version its options were of as each device was given what's new
    were, add = {}, DeviceService.add_what_is_new

    def seen(service, device_ids=None):
        were.update({one: service.get(one).options_version for one in device_ids or ()})
        return add(service, device_ids)

    monkeypatch.setattr(DeviceService, "add_what_is_new", seen)
    daemon = await begin()
    await were_read(daemon)
    await measures(daemon, running)
    await eventually(lambda: len(daemon.devices.get(resting.id).measurements) == 2)
    assert were == {running.id: 2, resting.id: 2}
    gained = daemon.devices.get(running.id).measurements[1]
    await eventually(lambda: gained.id in daemon.latest([gained.id]))


async def test_a_module_whose_options_take_long_to_convert_holds_up_no_other(begin, write):
    write()
    write("quick")
    daemon = await begin()
    await were_read(daemon)
    slow, quick = await activated(daemon, low=4), await activated(daemon, "quick", low=2)
    write(methods=UPGRADES, version=2, low="lowest")
    write("quick", methods=UPGRADES, version=2, low="lowest")
    daemon = await begin()
    await eventually(lambda: (status := daemon.status_of(quick.id)) is not None and status.last_values, 6)
    # Not started, and its options are as they were
    assert "are being converted" in daemon.status_of(slow.id).message
    assert daemon.devices.get(slow.id).options_version == 1


@pytest.mark.parametrize("busy", ["reading", "converting", "checking"])
async def test_a_stop_doesnt_wait_for_what_a_users_module_is_doing(begin, write, notes, database, busy):
    write(methods=CHECKS)
    daemon = await begin()
    await were_read(daemon)
    device = await activated(daemon, low=4)
    saving = None
    before = len(notes())
    if busy == "checking":
        saving = asyncio.create_task(asyncio.to_thread(daemon.devices.update, device.id, options={"low": 6}))
        await eventually(lambda: any("check" in line for line in notes()[before:]))
    else:
        if busy == "reading":
            write(top="time.sleep(60)")
        else:
            write(methods=UPGRADES, version=2, low="lowest")
        daemon = await begin()
        said = "mine run" if busy == "reading" else "upgrade_from_1"
        await eventually(lambda: any(said in line for line in notes()[before:]))
    began = time.monotonic()
    await daemon.stop()
    assert time.monotonic() - began < 3
    if saving is not None:
        with pytest.raises(CantCheck, match="Mycodo is stopping"):
            await saving
    # Nothing is decided about the device by that
    with database.read() as session:
        row = session.get(Device, device.id)
        assert row.enabled and row.options["low"] == 4 and row.module_options_version == 1


# Outputs after a daemon that ended without stopping


@pytest.mark.parametrize("changed", [False, True, "beside one that hangs"])
async def test_a_users_output_is_switched_off_after_a_crash(begin, database, tmp_path, changed, write):
    text = VALVES.replace("class Valves(Output):", f"class Valves(Output):\n    told = {str(tmp_path / 'told')!r}")
    text = re.sub(
        r"(    def set\(self[^\n]*\n)", r"\1        open(self.told, 'a').write(f'{channel} {state}\\n')\n", text
    )
    path = tmp_path / "mine" / "my_valves.py"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text.replace('"id": "valves"', '"id": "my_valves"'))
    daemon = await begin()
    await were_read(daemon)
    device = daemon.devices.add("output", "my_valves", options={"address": "1"})
    daemon.devices.update(device.id, enabled=True)
    await daemon.reload(device.id)
    await eventually(lambda: daemon.status_of(device.id).state == RUNNING)
    await begin(start=False)
    (tmp_path / "running").touch()
    (tmp_path / "told").unlink()
    if changed:
        path.write_text(path.read_text() + "\n# another\n")
    if changed == "beside one that hangs":
        write("hangs", top="time.sleep(60)", file="a_hangs.py")
    again = await begin(start=False)
    began = time.monotonic()
    assert await again.stop_outputs() is True
    assert "0 off" in (tmp_path / "told").read_text()
    # It waits for its own file, with the real limits: not for another's
    assert time.monotonic() - began < 8


# The web server


async def test_the_web_server_knows_what_the_daemon_read_and_runs_nothing(
    begin, write, notes, database, registry, tmp_path, monkeypatch
):
    monkeypatch.setattr(kept, "LOOK_EVERY", 0.0)
    write(methods=CHECKS)
    write("broken", top="raise OSError('no')")
    daemon = await begin()
    await were_read(daemon)
    line = DaemonClient(tmp_path / "daemon.sock")
    await line.close()
    line._client = httpx.AsyncClient(transport=httpx.ASGITransport(create_api(daemon)), base_url="http://daemon")
    config = Config(data_dir=tmp_path, run_dir=tmp_path / "run", cache_dir=tmp_path / "cache")
    known = KeptRegistry(Registry(), config.kept_modules)
    quick = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
    web = create_web(config, database=database, daemon=line, hasher=quick, registry=known)
    runs = notes("run")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web), base_url="http://mycodo.test") as browser:

        def token(page):
            return re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)

        first = {"name": "kyle", "password": "correct horse", "password_again": "correct horse"}
        await browser.post("/setup", data=first | {"csrf": token(await browser.get("/setup"))})
        csrf = token(await browser.get("/system"))
        offered = (await browser.get("/inputs/add")).text
        assert "Mine" in offered and "OSError: no" in offered
        assert notes("run") == runs
        path = (await browser.post("/inputs/add", data={"csrf": csrf, "module": "mine"})).headers["location"]
        path = path.split("?")[0]
        form = {"csrf": csrf, "name": "Mine", "period": "1", "log_level": "info"}
        form |= {f"shown.{name}": "1" for name in ("low", "high", "key")}
        said = await browser.post(path, data=form | {"option.low": "7", "option.high": "3"})
        assert said.status_code == 400 and "Low is above high" in said.text
        said = await browser.post(path, data=form | {"option.low": "2", "option.high": "3"})
        assert said.status_code == 303
        said = await browser.post(path, data=form | {"option.low": "7", "option.high": "9"})
        assert said.status_code == 400 and "so they aren&#39;t saved" in said.text
        assert str(os.getpid()) not in {line.split()[-1] for line in notes()}
        # The daemon isn't there: the pages are, and only what the module has to check can't be saved
        await line._client.aclose()
        line._client = httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=str(tmp_path / "none")))
        assert "Mine" in (await browser.get("/inputs")).text and (await browser.get(path)).status_code == 200
        said = await browser.post(path, data=form | {"option.low": "1", "option.high": "3"})
        assert said.status_code == 400 and "needs Mycodo&#39;s daemon" in said.text
    await line.close()
    # The daemon reads other files when it starts again: the pages know without a restart of their own
    write("another")
    await were_read(await begin())
    assert known.find("input", "another") is not None and known.find("input", "another").cls is None


def test_a_kept_file_that_makes_no_sense_is_as_good_as_none(tmp_path, caplog):
    file = tmp_path / "modules.json"
    for text in ("", "[]", "{", '{"format": 0, "files": {}}', '{"format": 1, "files": 5}', "\x00"):
        file.write_text(text)
        assert kept.read(file) == {}
    file.write_text('{"format": 1, "files": {"a": 5, "b": {}}}')
    known = KeptRegistry(Registry(), file)
    assert known.all() == [] and set(known.problems) == {"b"}
    # Of another version of Mycodo: read for the pages, and not taken for the daemon's start
    assert kept.read(file) == {"b": {}} and kept.read(file, same_versions=True) == {}
    kept.write(file, {"c": {}})
    assert kept.read(file, same_versions=True) == {"c": {}}
    kept.write(tmp_path / "not" / "there" / "modules.json", {})
    assert "couldn't be kept" in caplog.text
    # Nor does what can't be written as JSON end anything
    kept.write(file, {"d": {"declaration": {"links": {"a": b"bytes"}}}})
    assert "TypeError" in caplog.text and kept.read(file) == {"c": {}}


async def test_users_files_arent_run_without_a_service(database, store, tmp_path, write):
    write(methods=CHECKS)
    daemon = Daemon(database, Registry(), store, user_files=tmp_path / "mine")
    await daemon.start()
    try:
        await were_read(daemon)
        assert "can't be run on this system" in is_wrong(daemon, "mine.py")
    finally:
        await daemon.stop()


@pytest.mark.skipif("MYCODO_TEST_MODULES_SOCKET" not in os.environ, reason="The service for modules isn't set up here")
async def test_with_the_service_as_systemd_runs_it(database, store, tmp_path):
    folder = tmp_path / "mine"
    folder.mkdir()
    # Says which user its file is run as in its name. What it declares has to be the same each time, so it can't run.
    text = MINE.replace("{notes!r}", "'/dev/null'").format(
        name="mine", version=1, low="low", top="who = f'user {os.getuid()}'", methods=CHECKS
    )
    (folder / "mine.py").write_text(text.replace('"name": "Mine"', '"name": who'))
    (folder / "bad.py").write_text(text.replace("who =", "open('/var/lib/mycodo/mycodo.db'); who ="))
    path = Path(os.environ["MYCODO_TEST_MODULES_SOCKET"])
    daemon = Daemon(database, Registry(), store, modules_socket=path, user_files=folder)
    await daemon.start()
    try:
        await were_read(daemon)
        # Nobody's: not a device's, and not the daemon's
        assert FIRST_ID + 5000 <= int(daemon.registry.get("input", "mine").name.split()[1]) < FIRST_ID + 6000
        assert "PermissionError" in is_wrong(daemon, "bad.py")
        device = await asyncio.to_thread(daemon.devices.add, "input", "mine")
        with pytest.raises(InvalidOptions, match="Low is above high"):
            await asyncio.to_thread(daemon.devices.update, device.id, options={"low": 9, "high": 1})
        await asyncio.to_thread(daemon.devices.update, device.id, options={"low": 1, "high": 9})
    finally:
        await daemon.stop()
