# The fixtures of other files are used by name
# ruff: noqa: F811
"""Which libraries each of the users' modules runs with: the daemon's part, with the service for modules as the
tests have it and a stand-in for the program that installs."""

import asyncio
import contextlib
import os
import re
import sys
import time

import httpx
import pytest
from sqlalchemy import select

from mycodo.daemon import libraries as deciding
from mycodo.daemon.api import create_app as create_api
from mycodo.daemon.daemon import Daemon
from mycodo.daemon.libraries import (
    TYPED,
    DontFit,
    Installing,
    Libraries,
    LibrariesError,
    NothingBefore,
    Unusable,
)
from mycodo.daemon.runner import ERROR
from mycodo.db import Environment, ModuleLibraries, Setting
from mycodo.isolation.libraries import LibraryError, python_version
from mycodo.isolation.service import Modules
from mycodo.registry import InvalidOptions, Registry
from mycodo.services.devices import CantCheck
from tests.isolation import clients
from tests.isolation.packages import served, wheel

from ..helpers import eventually
from .test_apart import service  # noqa: F401
from .test_files import begin, measures, were_read  # noqa: F401

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(sys.platform == "win32", reason="A process copies itself on Linux only"),
]

A, B, C = ("input", "a"), ("input", "b"), ("function", "c")


@pytest.fixture
def installs(service, tmp_path):
    """The service has the stand-in to install with."""
    service.uv = clients.standin(tmp_path)
    return service


class Both:
    """What the daemon has for libraries: the service from its side, and what decides."""

    def __init__(self, database, path):
        self.modules = Modules(path, self._devices, self._environments)
        self.libraries = Libraries(database, self.modules)

    async def _devices(self):
        return []

    async def _environments(self):
        return await self.libraries.names()

    async def close(self):
        await self.libraries.close()
        self.modules.close()

    async def of(self, key):
        return next(one for one in (await self.libraries.overview())["modules"] if (one["kind"], one["id"]) == key)

    async def environments(self):
        """Those the database has, with their libraries, and those the service has."""
        kept = {one["name"]: one["libraries"] for one in (await self.libraries.overview())["environments"]}
        return kept, (await self.modules.about())["environments"]


@pytest.fixture
async def start(database, installs):
    """Starts what the daemon has for libraries, as at each start of Mycodo, after ending the one before."""
    started = []

    async def start():
        for one in started:
            await one.close()
        started[:] = [Both(database, installs.path)]
        return started[0]

    yield start
    for one in started:
        await one.close()


@pytest.fixture
async def both(start):
    return await start()


def module(*libraries, own=False):
    """What a module declares that needs these."""
    found = [re.fullmatch(r"([a-z-]+)(.*)", one).groups() for one in libraries]
    declared = {
        "dependencies": [
            {"pip": name, "version": versions, "imports": name.replace("-", "_")} for name, versions in found
        ]
    }
    return {**declared, "environment": "own"} if own else declared


async def need(both, key, declared):
    """A module is there, and a device of it is to be started: its libraries are installed, if they can be."""
    await both.libraries.look_after(key, declared)
    with contextlib.suppress(LibrariesError):
        await both.libraries.environment_of(key)
    # Also what's done after it, for nobody: the shared ones without what no module needs any more
    await both.libraries.idle()


def builds(database):
    """How many environments were ever begun."""
    with database.read() as session:
        last = session.get(Setting, deciding.LAST)
        return last.value if last is not None else 0


async def test_a_module_without_libraries_has_no_environment(both, database):
    await need(both, A, {})
    await need(both, B, {"dependencies": [{"apt": "i2c-tools"}]})
    assert await both.libraries.environment_of(A) is None
    assert await both.libraries.environment_of(B) is None
    # One that was never heard of
    assert await both.libraries.environment_of(C) is None
    assert (await both.libraries.overview())["modules"] == [] and builds(database) == 0


async def test_modules_share_one_environment_and_what_they_have_stays(both, database, installs):
    await need(both, A, module("one==1.5"))
    assert await both.libraries.environment_of(A) == "shared-1"
    await need(both, B, module("two"))
    # Built beside the first, which nothing runs with and is gone
    assert await both.libraries.environment_of(A) == await both.libraries.environment_of(B) == "shared-2"
    assert await both.environments() == ({"shared-2": ["one==1.5", "two==1.0"]}, ["shared-2"])
    assert not (installs.state / "environments/shared-1").exists()
    overview = await both.libraries.overview()
    assert overview["python"] == python_version() and overview["can_install"] and overview["problem"] == ""
    assert overview["environments"][0] == {
        "name": "shared-2",
        "shared": True,
        "libraries": ["one==1.5", "two==1.0"],
        "before": None,
        "ready": True,
        "modules": [["input", "a"], ["input", "b"]],
    }
    assert await both.of(A) == {
        "kind": "input",
        "id": "a",
        "needs": ["one==1.5"],
        "chose_own": False,
        "environment": "shared-2",
        "doesnt_fit_shared": False,
        "own_because": "",
        "problem": "",
        "tried_again_in": None,
        "system": [],
        "pending": False,
    }
    # One that needs what's there: nothing is built
    await need(both, C, module("one>=1", "two"))
    assert await both.libraries.environment_of(C) == "shared-2" and builds(database) == 2
    # It needs less, and one that needs nothing any more
    await need(both, C, module("two"))
    await need(both, B, {})
    assert await both.libraries.environment_of(B) is None and (await both.of(B))["needs"] == []
    assert await both.environments() == ({"shared-2": ["one==1.5", "two==1.0"]}, ["shared-2"])


async def test_at_each_start_everything_is_as_it_was(start, database, monkeypatch):
    both = await start()
    await need(both, A, module("one==1.5"))
    await need(both, B, module("two", own=True))
    before = await both.environments()
    for _ in range(2):
        both = await start()
        both.libraries.begin()
        # Nothing is looked up for a module that needs what it needed: that would take a network
        monkeypatch.setattr(both.libraries, "_find", None)
        await asyncio.gather(need(both, A, module("one==1.5")), need(both, B, module("two", own=True)))
        assert await both.environments() == before
        assert before == ({"shared-1": ["one==1.5"], "own-2": ["two==1.0"]}, ["own-2", "shared-1"])
    assert builds(database) == 2


async def test_a_module_that_doesnt_fit_gets_its_own_and_the_others_keep_theirs(both, database):
    await need(both, A, module("one==1.0", "two"))
    await need(both, B, module("one==2.0"))
    assert await both.libraries.environment_of(A) == "shared-1"
    assert await both.libraries.environment_of(B) == "own-2"
    assert (await both.of(B))["doesnt_fit_shared"] and not (await both.of(B))["chose_own"]
    assert "doesn't fit with what the other modules use" in (await both.of(B))["own_because"]
    assert await both.environments() == (
        {"shared-1": ["one==1.0", "two==1.0"], "own-2": ["one==2.0"]},
        ["own-2", "shared-1"],
    )
    # The other one doesn't need that any more: it has what it had at once, and afterwards the shared ones are
    # built without it. The one with its own stays where it is: it didn't change.
    await both.libraries.look_after(A, module("two"))
    assert await both.libraries.environment_of(A) == "shared-1" and builds(database) == 2
    await both.libraries.idle()
    assert await both.libraries.environment_of(A) == "shared-3"
    await need(both, B, module("one==2.0"))
    assert await both.libraries.environment_of(B) == "own-2" and builds(database) == 3
    assert await both.environments() == ({"shared-3": ["two==1.0"], "own-2": ["one==2.0"]}, ["own-2", "shared-3"])
    # Until a user asks: it fits now, and what the other has stays
    await both.libraries.choose(B, module("one==2.0"), own=False)
    assert await both.libraries.environment_of(A) == await both.libraries.environment_of(B) == "shared-4"
    assert await both.environments() == ({"shared-4": ["one==2.0", "two==1.0"]}, ["shared-4"])
    assert not (await both.of(B))["doesnt_fit_shared"]


async def test_one_with_its_own_for_not_fitting_goes_back_when_it_changes_and_fits(both, database):
    await need(both, A, module("one==1.0"))
    await need(both, B, module("one==2.0"))
    assert await both.libraries.environment_of(B) == "own-2"
    # A user asks for the shared one, and it doesn't fit: it keeps what it has
    with pytest.raises(DontFit, match="doesn't fit with what the other modules use.*No solution found"):
        await both.libraries.choose(B, module("one==2.0"), own=False)
    assert await both.libraries.environment_of(B) == "own-2" and (await both.of(B))["doesnt_fit_shared"]
    # It changes, and still doesn't fit: its own again, and the others' untouched
    await need(both, B, module("one==3.0"))
    assert await both.libraries.environment_of(B) == "own-3"
    assert await both.environments() == ({"shared-1": ["one==1.0"], "own-3": ["one==3.0"]}, ["own-3", "shared-1"])
    await need(both, B, module("one>=1"))
    assert await both.libraries.environment_of(B) == "shared-1" and not (await both.of(B))["doesnt_fit_shared"]
    assert (await both.of(B))["own_because"] == ""
    assert await both.environments() == ({"shared-1": ["one==1.0"]}, ["shared-1"])
    assert builds(database) == 3


async def test_its_own_because_its_file_or_a_user_says_so(both, database):
    await need(both, A, module("one"))
    await need(both, B, module("one", own=True))
    assert await both.libraries.environment_of(A) == "shared-1"
    assert await both.libraries.environment_of(B) == "own-2"
    assert not (await both.of(B))["doesnt_fit_shared"]
    with pytest.raises(LibrariesError, match="file asks for libraries of its own"):
        await both.libraries.choose(B, module("one", own=True), own=False)
    # A user's choice, which stays over starts and changes of the module
    await both.libraries.choose(A, module("one"), own=True)
    assert await both.libraries.environment_of(A) == "own-3" and (await both.of(A))["chose_own"]
    assert await both.environments() == ({"own-2": ["one==1.0"], "own-3": ["one==1.0"]}, ["own-2", "own-3"])
    await need(both, A, module("one"))
    assert await both.libraries.environment_of(A) == "own-3"
    await need(both, A, module("one", "two"))
    assert await both.libraries.environment_of(A) == "own-4" and (await both.of(A))["chose_own"]
    await both.libraries.choose(A, module("one", "two"), own=False)
    assert await both.libraries.environment_of(A) == "shared-5" and not (await both.of(A))["chose_own"]
    # The file doesn't ask for its own any more
    await need(both, B, module("one"))
    assert await both.libraries.environment_of(B) == "shared-5"
    assert await both.environments() == ({"shared-5": ["one==1.0", "two==1.0"]}, ["shared-5"])


async def test_what_is_typed_in_counts_as_one_module(start):
    both = await start()
    await need(both, A, module("one==1.0"))
    await both.libraries.set_typed(["two", "Three >= 2"])
    assert await both.libraries.environment_of(TYPED) == "shared-2"
    assert (await both.of(TYPED))["needs"] == ["three>=2", "two"]
    with pytest.raises(LibraryError):
        await both.libraries.set_typed(["two", "https://example.com/three.whl"])
    with pytest.raises(LibrariesError, match="No solution found"):
        await both.libraries.set_typed(["two", "nothing-fits"])
    with pytest.raises(LibrariesError, match="Failed to build `breaks`"):
        await both.libraries.set_typed(["two", "breaks"])
    # As it was, and it can be used
    assert await both.libraries.environment_of(TYPED) == "shared-2"
    assert (await both.of(TYPED))["needs"] == ["three>=2", "two"]
    both = await start()
    both.libraries.begin()
    assert await both.libraries.environment_of(TYPED) == "shared-2"
    await both.libraries.set_typed([])
    assert await both.libraries.environment_of(TYPED) is None


async def test_libraries_that_cant_be_had_say_why_and_are_tried_again(both, database, monkeypatch):
    await need(both, A, module("one"))
    await need(both, B, module("two", "breaks"))
    with pytest.raises(LibrariesError, match="Failed to build `breaks`(.|\n)*the last line"):
        await both.libraries.environment_of(B)
    about = await both.of(B)
    assert about["environment"] is None and len(about["problem"]) <= deciding.WHY_MOST
    await need(both, C, module("nothing-fits"))
    with pytest.raises(LibrariesError, match="No solution found"):
        await both.libraries.environment_of(C)
    await need(both, C, {"dependencies": [{"pip": "one", "version": "1.2"}]})
    with pytest.raises(LibrariesError, match="says how it compares"):
        await both.libraries.environment_of(C)
    # The others have theirs, and nothing is left of what failed
    assert await both.libraries.environment_of(A) == "shared-1"
    assert await both.environments() == ({"shared-1": ["one==1.0"]}, ["shared-1"])
    # Not at every start of a device
    tried = builds(database)
    with pytest.raises(LibrariesError):
        await both.libraries.environment_of(B)
    assert builds(database) == tried
    assert 295 <= (await both.of(B))["tried_again_in"] <= 300

    async def later(seconds, key=B):
        """Whether it's tried again when a device of it is started that much later."""
        both.libraries._decided_at[key] -= seconds
        before = builds(database)
        with pytest.raises(LibrariesError, match="Failed to build"):
            await both.libraries.environment_of(key)
        return builds(database) > before

    # After a while, and after twice as long each time it fails again: not every few minutes for good
    assert not await later(200) and await later(100)
    assert not await later(500) and await later(100)
    assert not await later(1100) and await later(100)
    assert 2395 <= (await both.of(B))["tried_again_in"] <= 2400
    # At once when a user asks, and from then on as after the first time
    tried = builds(database)
    await both.libraries.try_again(B)
    assert builds(database) == tried + 1
    assert not await later(200) and await later(100) and not await later(500)
    with pytest.raises(LibrariesError, match="isn't there"):
        await both.libraries.try_again(("input", "unknown"))
    # A file that's read again and says the same is tried when a device is next started, and counts on
    await both.libraries.look_after(B, module("two", "breaks"))
    assert (await both.of(B))["tried_again_in"] == 0
    assert await later(0) and not await later(1100) and await later(100)
    # One that says something else is new
    await both.libraries.look_after(B, module("breaks", "one"))
    assert await later(0) and not await later(200) and await later(100)
    # It changes, and can be had
    await need(both, B, module("two"))
    assert await both.libraries.environment_of(B) == await both.libraries.environment_of(A)
    assert (await both.of(B))["problem"] == ""


async def test_nothing_is_installed_for_a_module_until_its_needed(both, database, monkeypatch):
    await both.libraries.look_after(A, module("one", "sleeps==1.5"))
    await both.libraries.look_after(B, module("breaks"))
    assert builds(database) == 0 and (await both.libraries.overview())["modules"] == []
    assert await both.environments() == ({}, [])
    # Someone who can't wait for minutes is told so, and it goes on
    monkeypatch.setattr(deciding, "SHORT_WAIT", 0.3)
    for _ in range(2):
        with pytest.raises(Installing, match="are being installed"):
            await both.libraries.environment_of(A, wait=False)
    assert (await both.of(A))["pending"]
    assert await both.libraries.environment_of(A) == "shared-1"
    assert await both.libraries.environment_of(A, wait=False) == "shared-1"
    assert builds(database) == 1
    # A change of its file is installed when it's next needed, too
    await both.libraries.look_after(A, module("one", "two"))
    await both.libraries.idle()
    assert builds(database) == 1
    assert await both.libraries.environment_of(A) == "shared-2"
    assert (await both.environments())[0] == {"shared-2": ["one==1.0", "two==1.0"]}


async def test_a_new_shared_one_is_tried_before_anyone_has_it(both, database, monkeypatch):
    monkeypatch.setattr(deciding, "TRY_FIRST", 1.5)
    monkeypatch.setattr(deciding, "TRY_EACH", 0.0)
    await need(both, A, module("one"))
    # A library whose file that's run when it's found takes long: for every module that would share it
    await need(both, B, module("slow-pth==30"))
    assert await both.libraries.environment_of(A) == "shared-1"
    assert (await both.of(B))["environment"] == "own-3" and (await both.of(B))["doesnt_fit_shared"]
    # One that breaks what another module imports, without changing a file of it
    await need(both, C, module("shadows-one"))
    assert (await both.of(C))["environment"] == "own-5" and (await both.of(C))["doesnt_fit_shared"]
    assert await both.environments() == (
        {"shared-1": ["one==1.0"], "own-3": ["slow-pth==30"], "own-5": ["shadows-one==1.0"]},
        ["own-3", "own-5", "shared-1"],
    )
    # A user asks for the shared one, and is told why not
    with pytest.raises(Unusable, match="doesn't fit with what the other modules use.*import one: RuntimeError"):
        await both.libraries.choose(C, module("shadows-one"), own=False)
    with pytest.raises(Unusable, match="Loading them didn't finish in 2 seconds"):
        await both.libraries.choose(B, module("slow-pth==30"), own=False)
    assert await both.libraries.environment_of(A) == "shared-1" and builds(database) == 7
    # What a library prints when it's found doesn't count as an answer
    await need(both, ("input", "d"), module("with-pth"))
    assert await both.libraries.environment_of(("input", "d")) == await both.libraries.environment_of(A) == "shared-8"


async def test_a_library_cant_change_what_another_module_has(both, database, installs, monkeypatch):
    await need(both, A, module("one==1.5"))
    # It writes into a file of the library that the other module uses
    await need(both, B, module("overwrites"))
    assert await both.libraries.environment_of(A) == "shared-1"
    assert (await both.of(B))["environment"] == "own-3" and (await both.of(B))["doesnt_fit_shared"]
    assert (installs.state / "environments/shared-1/venv").is_dir()
    with pytest.raises(Unusable, match="a file of a library that other modules have already isn't what it was") as said:
        await both.libraries.choose(B, module("overwrites"), own=False)
    # Its own library did that: the shared ones installed afresh would be no other for it, and it isn't said
    why = (await both.of(B))["own_because"]
    assert "isn't what it was" in why and "afresh" not in why and "afresh" not in str(said.value)
    # What can't be let stand anywhere is said on the module, and nothing is left of it
    await need(both, C, module("leaves-a-link"))
    with pytest.raises(LibrariesError, match="couldn't be installed.*a link that leads out of where"):
        await both.libraries.environment_of(C)
    assert await both.environments() == (
        {"shared-1": ["one==1.5"], "own-3": ["overwrites==1.0"]},
        ["own-3", "shared-1"],
    )

    # Versions that come back other than they're kept aren't taken
    asked = both.libraries._ask

    async def another(process, message, *more, **named):
        said = await asked(process, message, *more, **named)
        if message["do"] == "resolve":
            said["pins"] = [one.replace("one==1.5", "one==9.9") for one in said["pins"]]
        return said

    monkeypatch.setattr(both.libraries, "_ask", another)
    await need(both, ("input", "d"), module("one", "two"))
    with pytest.raises(LibrariesError, match="one==1.5 is kept, and what was found has one==9.9"):
        await both.libraries.environment_of(("input", "d"))
    assert await both.libraries.environment_of(A) == "shared-1"


async def test_a_module_with_a_library_of_the_systems_keeps_the_systems_versions(both, database, monkeypatch):
    asked, sent = both.libraries._ask, []

    async def noted(process, message, *more, **named):
        sent.append(message)
        return await asked(process, message, *more, **named)

    monkeypatch.setattr(both.libraries, "_ask", noted)
    plain, camera = module("one"), module("two")
    camera["dependencies"].append({"apt": "python3-picamera2"})
    await need(both, A, plain)
    # A package of the system's that isn't a library for Python keeps nothing
    plain["dependencies"].append({"apt": "i2c-tools"})
    await need(both, A, plain)
    assert [one["system"] for one in sent if one["do"] == "resolve"] == [[]]
    await need(both, B, camera)
    assert (await both.of(B))["system"] == ["python3-picamera2"] and (await both.of(A))["system"] == []
    # For all that share with it, from then on
    assert [one["system"] for one in sent if one["do"] == "resolve"] == [[], ["python3-picamera2"]]
    await need(both, C, module("three"))
    assert [one["system"] for one in sent if one["do"] == "resolve"][-1] == ["python3-picamera2"]
    # It names none any more: that's a change of the module, and nothing has to be built for it
    built = builds(database)
    await need(both, B, module("two"))
    assert (await both.of(B))["system"] == [] and builds(database) == built


async def test_versions_are_found_afresh_when_a_user_asks(both, database):
    await need(both, A, module("one==1.5", "two"))
    await need(both, A, module("one>=1", "two"))
    await need(both, B, module("three", own=True))
    # As it was first built, though something newer would do
    assert await both.environments() == ({"shared-1": ["one==1.5", "two==1.0"], "own-2": ["three==1.0"]}, ANY)
    assert await both.libraries.update("shared-1") == [A]
    assert await both.libraries.environment_of(A) == "shared-3"
    assert await both.environments() == ({"shared-3": ["one==1.0", "two==1.0"], "own-2": ["three==1.0"]}, ANY)
    # Nothing newer: nothing is built, and nobody moves
    assert await both.libraries.update("shared-3") == [] and await both.libraries.update("own-2") == []
    assert builds(database) == 3
    # The versions before are kept, and a user can have them again: built beside, and the ones left are kept
    overview = await both.libraries.overview()
    assert [one["before"] for one in overview["environments"]] == [["one==1.5", "two==1.0"], None]
    assert await both.libraries.go_back("shared-3") == [A]
    assert await both.libraries.environment_of(A) == "shared-4"
    overview = await both.libraries.overview()
    assert overview["environments"][0]["libraries"] == ["one==1.5", "two==1.0"]
    assert overview["environments"][0]["before"] == ["one==1.0", "two==1.0"]
    assert await both.libraries.go_back("shared-4") == [A]
    assert (await both.environments())[0]["shared-5"] == ["one==1.0", "two==1.0"]
    with pytest.raises(NothingBefore, match="its versions weren't updated"):
        await both.libraries.go_back("own-2")
    with pytest.raises(LookupError, match="no environment shared-1"):
        await both.libraries.go_back("shared-1")
    # One that isn't there for this Python has nothing to be compared with, and is updated all the same
    set_rows(database, shared_5={"python": "2.7", "pins": ["one==1.5", "two==1.0"]})
    assert await both.libraries.update("shared-5") == [A]
    assert (await both.environments())[0]["shared-6"] == ["one==1.0", "two==1.0"]
    assert builds(database) == 6
    with pytest.raises(LookupError, match="no environment shared-1"):
        await both.libraries.update("shared-1")
    # What can't be found or built leaves everything as it is
    with database.write() as session:
        session.get(ModuleLibraries, B).needs = ["three", "breaks"]
    with pytest.raises(LibrariesError, match="Failed to build `breaks`"):
        await both.libraries.update("own-2")
    assert await both.libraries.environment_of(B) == "own-2"


async def test_one_that_cant_be_had_doesnt_hold_up_the_others_when_mycodo_starts(start, database):
    both = await start()
    await need(both, A, module("one"))
    await need(both, B, module("breaks"))
    await need(both, C, module())
    assert "Failed to build" in (await both.of(B))["problem"]
    built = builds(database)

    # The next start. Whatever is found or installed takes its time.
    both = await start()
    asked, sent = both.libraries._ask, []

    async def slow(process, message, *more, **named):
        sent.append(message["do"])
        await asyncio.sleep(2)
        return await asked(process, message, *more, **named)

    both.libraries._ask = slow
    both.libraries.begin()
    for key, declared in ((A, module("one")), (B, module("breaks")), (C, module())):
        await both.libraries.look_after(key, declared)
    await both.libraries.idle()
    # Nothing was found or installed for any of them, also not for the one that failed
    assert sent == [] and builds(database) == built
    # That one is tried again when a device of it is started. The others don't wait for it.
    failing = asyncio.ensure_future(both.libraries.environment_of(B))
    await asyncio.sleep(0.3)
    began = time.monotonic()
    assert await both.libraries.environment_of(A) == "shared-1"
    assert await both.libraries.environment_of(C) is None
    assert await both.libraries.environment_of(TYPED) is None
    # Nor does a file that's read while it goes on
    await both.libraries.look_after(A, module("one"))
    await both.libraries.look_after(("input", "new"), module("two"))
    assert await both.libraries.environment_of(A) == "shared-1"
    assert time.monotonic() - began < 1.5 and sent == ["resolve"] and not failing.done()
    with pytest.raises(LibrariesError, match="couldn't be installed"):
        await failing


async def test_what_a_library_runs_when_its_found_is_tried_though_no_module_names_it(both, database, monkeypatch):
    monkeypatch.setattr(deciding, "TRY_FIRST", 1.5)
    monkeypatch.setattr(deciding, "TRY_EACH", 0.0)
    # It doesn't say what it imports
    await need(both, A, {"dependencies": [{"pip": "one"}]})
    await need(both, B, module("slow-pth==30"))
    assert await both.libraries.environment_of(A) == "shared-1"
    assert (await both.of(B))["environment"] == "own-3" and (await both.of(B))["doesnt_fit_shared"]
    assert "can't run with the libraries the other modules share" in (await both.of(B))["own_because"]
    # Each import that's named has its time besides: here that's enough for what takes 2 seconds
    monkeypatch.setattr(deciding, "TRY_EACH", 60.0)
    await need(both, C, module("two"))
    await need(both, ("input", "d"), module("slow-pth==2"))
    assert (await both.of(("input", "d")))["environment"] == await both.libraries.environment_of(A) == "shared-5"


async def test_what_only_a_module_thats_gone_needed_goes_from_the_shared_ones(start, database):
    both = await start()
    await need(both, A, module("one==1.5"))
    await need(both, A, module("one"))
    await need(both, B, module("two"))
    assert await both.environments() == ({"shared-2": ["one==1.5", "two==1.0"]}, ["shared-2"])
    # A start at which not every file of the users could be read: nothing is forgotten
    both = await start()
    await both.libraries.look_after(A, module("one"))
    await both.libraries.all_are_known(gone_for_sure=False)
    await both.libraries.idle()
    assert (await both.of(B))["environment"] == "shared-2" and builds(database) == 2
    # Gone for sure: what's kept for it goes, and the shared ones are built without what only it needed.
    # The versions the others have stay.
    await both.libraries.all_are_known(gone_for_sure=True)
    assert await both.libraries.environment_of(A) == "shared-2"
    await both.libraries.idle()
    assert await both.environments() == ({"shared-3": ["one==1.5"]}, ["shared-3"])
    assert await both.libraries.environment_of(A) == "shared-3"
    assert [one["id"] for one in (await both.libraries.overview())["modules"]] == ["a"]
    # Nothing more to take out: nothing is built at the next start
    both = await start()
    await both.libraries.look_after(A, module("one"))
    await both.libraries.all_are_known(gone_for_sure=True)
    await both.libraries.idle()
    assert builds(database) == 3


async def test_what_cant_be_taken_out_now_is_at_another_start(start, database, installs):
    both = await start()
    await need(both, A, module("one"))
    await need(both, B, module("two"))
    # Nothing installs now, as without a network
    standin, installs.uv = installs.uv, None
    both = await start()
    await both.libraries.look_after(A, module("one"))
    await both.libraries.all_are_known(gone_for_sure=True)
    await both.libraries.idle()
    assert await both.environments() == ({"shared-2": ["one==1.0", "two==1.0"]}, ["shared-2"])
    assert await both.libraries.environment_of(A) == "shared-2"
    # The next start knows of nothing that's gone, and of what's still to do
    installs.uv = standin
    both = await start()
    await both.libraries.look_after(A, module("one"))
    await both.libraries.all_are_known(gone_for_sure=False)
    await both.libraries.idle()
    assert await both.environments() == ({"shared-3": ["one==1.0"]}, ["shared-3"])
    # And once it's done, it's done
    both = await start()
    await both.libraries.look_after(A, module("one"))
    await both.libraries.all_are_known(gone_for_sure=True)
    await both.libraries.idle()
    assert builds(database) == 3


async def test_going_back_has_what_the_modules_need_now(both, database):
    await need(both, A, module("one==1.5", "two"))
    await need(both, A, module("one>=1", "two"))
    assert await both.libraries.update("shared-1") == [A]
    # One came since, and one needs less: the versions before stay kept through both
    await need(both, C, module("three"))
    await need(both, A, module("one>=1"))
    now = await both.libraries.environment_of(A)
    overview = (await both.libraries.overview())["environments"]
    assert [(one["libraries"], one["before"]) for one in overview] == [
        (["one==1.0", "three==1.0"], ["one==1.5", "two==1.0"])
    ]
    assert sorted(await both.libraries.go_back(now)) == sorted([A, C])
    back = await both.libraries.environment_of(C)
    overview = (await both.libraries.overview())["environments"]
    assert [(one["name"], one["libraries"], one["before"]) for one in overview] == [
        (back, ["one==1.5", "three==1.0"], ["one==1.0", "three==1.0"])
    ]
    # What the versions before don't fit any more can't be gone back to, and all stays
    await need(both, A, module("one==1.0"))
    now = await both.libraries.environment_of(A)
    with database.write() as session:
        session.get(Environment, now).before = ["one==1.5", "three==1.0"]
    with pytest.raises(DontFit):
        await both.libraries.go_back(now)
    assert await both.libraries.environment_of(A) == await both.libraries.environment_of(C) == now


async def test_what_cant_be_built_without_whats_left_over_isnt_tried_at_every_start(start, database):
    both = await start()
    # It changes a file of another library, which the others have run with since
    await need(both, B, module("one", "overwrites"))
    await need(both, A, module("one"))
    assert await both.environments() == ({"shared-1": ["one==1.0", "overwrites==1.0"]}, ["shared-1"])
    both = await start()
    await both.libraries.look_after(A, module("one"))
    await both.libraries.all_are_known(gone_for_sure=True)
    await both.libraries.idle()
    # Built without it, that file isn't what it was: nobody is moved, and it's said why
    assert await both.libraries.environment_of(A) == "shared-1" and builds(database) == 2
    stays = (await both.libraries.overview())["surplus_stays"]
    assert "isn't what it was" in stays and "To have all of shared-1 installed afresh, update it" in stays
    # Not again at each start
    both = await start()
    await both.libraries.look_after(A, module("one"))
    await both.libraries.all_are_known(gone_for_sure=True)
    await both.libraries.idle()
    assert builds(database) == 2 and (await both.libraries.overview())["surplus_stays"]
    # When a module next leaves it or needs less, there's something new to try
    await need(both, C, module("overwrites"))
    assert await both.libraries.environment_of(C) == "shared-1" and builds(database) == 2
    await need(both, C, module())
    assert builds(database) == 3 and (await both.libraries.overview())["surplus_stays"]
    assert await both.libraries.environment_of(A) == "shared-1"
    # Nor can newer versions be had, as nothing that's built is like it
    with pytest.raises(Unusable, match="isn't what it was.*To have all of shared-1 installed afresh, update it"):
        await both.libraries.update("shared-1")
    # A user's way out: all of it afresh, tried, and compared with nothing
    assert await both.libraries.update("shared-1", compare=False) == [A]
    await both.libraries.idle()
    assert await both.environments() == ({"shared-5": ["one==1.0"]}, ["shared-5"])
    assert (await both.libraries.overview())["surplus_stays"] == ""
    kept = (await both.libraries.overview())["environments"][0]["before"]
    assert kept == ["one==1.0", "overwrites==1.0"]
    # Also when no version changes. What can be gone back to is still what it was before they last did.
    assert await both.libraries.update("shared-5") == []
    assert await both.libraries.update("shared-5", compare=False) == [A]
    assert await both.libraries.environment_of(A) == "shared-6"
    now = (await both.libraries.overview())["environments"][0]
    assert (now["name"], now["libraries"], now["before"]) == ("shared-6", ["one==1.0"], kept)


def test_how_long_until_libraries_are_tried_again():
    assert deciding.again_after(1, 0.0) == deciding.again_after(0, 2.0) == 300
    assert [deciding.again_after(times, 10.0) for times in (2, 3, 4, 9)] == [600, 1200, 2400, 76800]
    # One that took long to fail isn't what the system does from then on
    assert deciding.again_after(1, 2400.0) == 7200 and deciding.again_after(2, 2400.0) == 14400
    # A day at most
    assert deciding.again_after(10, 0.0) == deciding.again_after(5000, 1e9) == 86400


def test_a_proxys_password_isnt_shown():
    for address, shown in (
        ("http://192.0.2.2:3128", "http://192.0.2.2:3128"),
        ("http://someone:secret@192.0.2.2:3128", "http://someone@192.0.2.2:3128"),
        ("socks5h://someone:se:cr/et@[2001:db8::1]:1080/", "socks5h://someone@[2001:db8::1]:1080/"),
        ("https://:secret@proxy.example", "https://proxy.example"),
        ("https://someone@proxy.example", "https://someone@proxy.example"),
    ):
        assert deciding.without_password(address) == shown


async def test_a_module_that_gets_its_own_keeps_the_versions_it_ran_with(both, database):
    await need(both, A, module("one==1.5", "two"))
    await need(both, B, module("one"))
    assert await both.environments() == ({"shared-1": ["one==1.5", "two==1.0"]}, ["shared-1"])
    await both.libraries.choose(B, module("one"), own=True)
    await both.libraries.idle()
    assert await both.environments() == ({"shared-1": ["one==1.5", "two==1.0"], "own-2": ["one==1.5"]}, ANY)
    # One that doesn't fit with what it ran with gets the newest that fit what it needs
    await need(both, C, module("one", "three"))
    assert (await both.environments())[0]["shared-3"] == ["one==1.5", "three==1.0", "two==1.0"]
    await need(both, C, module("one", "three", "two==2.0"))
    assert (await both.of(C))["doesnt_fit_shared"]
    assert (await both.environments())[0][(await both.of(C))["environment"]] == ["one==1.0", "three==1.0", "two==2.0"]


async def test_one_library_that_cant_be_had_again_doesnt_stop_all_that_share(start, database):
    both = await start()
    await need(both, A, module("one==1.5"))
    await need(both, B, module("two"))
    # As after an upgrade of the system, and what one of them needs can't be built for the new Python
    with database.write() as session:
        session.get(ModuleLibraries, B).needs = ["breaks"]
    set_rows(database, shared_2={"python": "2.7", "pins": ["breaks==1.0", "one==1.5"]})
    both = await start()
    await both.libraries.look_after(A, module("one==1.5"))
    await both.libraries.look_after(B, module("breaks"))
    with pytest.raises(LibrariesError, match="Failed to build `breaks`"):
        await both.libraries.environment_of(B)
    # The other one has its own from now on, with the version it had
    own = await both.libraries.environment_of(A)
    assert own.startswith("own") and (await both.of(A))["doesnt_fit_shared"]
    # Which isn't that it didn't fit, and its page says so
    why = (await both.of(A))["own_because"]
    assert "shared with other modules couldn't be installed again" in why and "Failed to build `breaks`" in why
    assert (await both.environments())[0][own] == ["one==1.5"]
    # And the same at the next start, without anything being installed
    built = builds(database)
    both = await start()
    await both.libraries.look_after(A, module("one==1.5"))
    assert await both.libraries.environment_of(A) == own and builds(database) == built


async def test_without_what_installs_a_module_that_has_its_libraries_runs(start, database, installs):
    both = await start()
    await need(both, A, module("one"))
    installs.uv = None
    both = await start()
    await both.libraries.look_after(A, module("one"))
    await both.libraries.look_after(B, module("two"))
    assert not (await both.libraries.overview())["can_install"]
    assert await both.libraries.environment_of(A) == "shared-1"
    with pytest.raises(LibrariesError, match="uv, which installs them, isn't there"):
        await both.libraries.environment_of(B)
    assert await both.libraries.environment_of(A) == "shared-1"


async def test_stopping_lets_go_of_whoever_waits_at_once(start, database):
    both = await start()
    both.libraries.look_after(A, module("sleeps==60"))
    waits = asyncio.ensure_future(both.libraries.environment_of(A))
    await asyncio.sleep(0.5)
    began = time.monotonic()
    # Nothing is waited for here: the Outputs are stopped next
    both.libraries.stopping()
    with pytest.raises((LibrariesError, asyncio.CancelledError)):
        await waits
    assert time.monotonic() - began < 1
    with pytest.raises(LibrariesError, match="Mycodo is stopping"):
        await both.libraries.environment_of(A)
    await both.libraries.close()
    assert time.monotonic() - began < 5


async def test_a_start_without_the_users_folder_forgets_no_modules_versions(begin, uses, installs, database, tmp_path):
    uses(versions="==1.5")
    daemon = await begin()
    await were_read(daemon)
    device = await activated(daemon, "uses")
    built = builds(database)
    # As when the disk it's on isn't there at a start
    (tmp_path / "mine").rename(tmp_path / "away")
    daemon = await begin()
    await were_read(daemon)
    await daemon.libraries.idle()
    overview = await daemon.libraries.overview()
    assert [one["id"] for one in overview["modules"]] == ["uses"] and len(overview["environments"]) == 1
    (tmp_path / "away").rename(tmp_path / "mine")
    daemon = await begin()
    await were_read(daemon)
    await measures(daemon, device)
    assert daemon.status_of(device.id).last_values == {0: 1.5} and builds(database) == built


class _Any:
    def __eq__(self, other):
        return True


ANY = _Any()


def set_rows(database, **changes):
    """Change what the database has of environments, by name."""
    with database.write() as session:
        for row in session.scalars(select(Environment)):
            for field, value in changes.get(row.name.replace("-", "_"), {}).items():
                setattr(row, field, value)


async def test_for_another_python_the_same_versions_are_installed_again(start, database, installs):
    both = await start()
    await need(both, A, module("one==1.5"))
    await need(both, B, module("two", own=True))
    await need(both, C, module("three", own=True))
    folder = installs.state / "environments/shared-1"
    first = folder.stat().st_ctime_ns
    # As after an upgrade of the system: built for a Python that isn't this one
    set_rows(database, shared_1={"python": "2.7"}, own_2={"python": "2.7", "pins": ["breaks==1.0"]})
    both = await start()
    assert not (await both.libraries.overview())["environments"][0]["ready"]
    await asyncio.gather(
        need(both, A, module("one==1.5")),
        need(both, B, module("two", own=True)),
        need(both, C, module("three", own=True)),
    )
    assert await both.libraries.environment_of(A) == "shared-1" and folder.stat().st_ctime_ns != first
    assert (await both.libraries.overview())["environments"][0]["ready"]
    assert await both.libraries.environment_of(C) == "own-3"
    with pytest.raises(LibrariesError, match="installed for Python 2.7, and couldn't be installed again(.|\n)*breaks"):
        await both.libraries.environment_of(B)
    kept, there = await both.environments()
    assert kept["shared-1"] == ["one==1.5"] and there == ["own-3", "shared-1"]
    assert builds(database) == 3
    # Once it can be installed, it has the versions it had
    set_rows(database, own_2={"pins": ["two==1.0"]})
    await both.libraries.try_again(B)
    assert await both.libraries.environment_of(B) == "own-2"
    assert (await both.environments())[0]["own-2"] == ["two==1.0"] and builds(database) == 3


async def test_an_environment_thats_gone_is_built_again(both, database, installs):
    await need(both, A, module("one==1.5"))
    await both.modules.forget_environment("shared-1")
    assert not (installs.state / "environments/shared-1").exists()
    # What a start of the module does when the service has none for it
    both.libraries.doubt(A)
    assert both.libraries.is_waited_for(A)
    assert await both.libraries.environment_of(A) == "shared-1"
    assert await both.environments() == ({"shared-1": ["one==1.5"]}, ["shared-1"])
    assert builds(database) == 1


async def test_while_the_service_cant_be_asked_nothing_is_changed(start, database, installs, monkeypatch):
    both = await start()
    await need(both, A, module("one==1.5"))
    both = await start()
    there = installs.path.rename(installs.path.with_name("away"))
    await need(both, A, module("one==1.5"))
    await need(both, B, module("two"))
    for key in (A, B):
        with pytest.raises(LibrariesError, match="couldn't be looked at. The service that runs users' modules"):
            await both.libraries.environment_of(key)
    # Nothing is kept of that: not a word against a module that has what it needs
    with database.read() as session:
        assert [(row.module_id, row.problem, row.environment) for row in session.scalars(select(ModuleLibraries))] == [
            ("a", "", "shared-1")
        ]
    there.rename(installs.path)
    monkeypatch.setattr(both.modules, "_not_before", 0.0, raising=False)
    # At the next start of a device, without waiting
    assert await both.libraries.environment_of(A) == "shared-1"
    assert await both.libraries.environment_of(B) == "shared-2"
    assert builds(database) == 2


async def test_whoever_starts_a_module_waits_for_its_libraries(both):
    looked = both.libraries.look_after(A, module("sleeps==0.7", "one"), now=True)
    began = time.monotonic()
    assert (await both.of(A))["pending"]
    assert await both.libraries.environment_of(A) == "shared-1" and time.monotonic() - began > 0.6
    await looked
    # Several at once: one after the other, each with what the one before left
    await asyncio.gather(
        need(both, B, module("two")),
        need(both, C, module("one==2.0")),
        need(both, A, module("one")),
    )
    assert await both.libraries.environment_of(B) == await both.libraries.environment_of(A)
    assert (await both.of(C))["doesnt_fit_shared"]


async def test_stopping_doesnt_wait_for_what_is_being_installed(start, database):
    both = await start()
    await need(both, A, module("one"))
    both.libraries.look_after(B, module("sleeps==60"), now=True)
    await asyncio.sleep(0.5)
    began = time.monotonic()
    await both.libraries.close()
    assert time.monotonic() - began < 5
    both = await start()
    await need(both, A, module("one"))
    # Nothing of it is left, and it's installed when it's looked after again
    assert await both.environments() == ({"shared-1": ["one==1.0"]}, ["shared-1"])
    await need(both, B, module("two"))
    assert await both.libraries.environment_of(B) == "shared-3"


async def test_a_module_thats_gone_keeps_no_libraries(start, database):
    both = await start()
    await need(both, A, module("one==1.0"))
    await need(both, B, module("two", own=True))
    await need(both, C, module("three"))
    both = await start()
    await need(both, A, module("one==1.0"))
    # A file couldn't be used, and can be one of those: they keep what they have, and it isn't changed for others
    await both.libraries.all_are_known(gone_for_sure=False)
    await need(both, ("input", "new"), module("three==2.0"))
    assert (await both.of(("input", "new")))["doesnt_fit_shared"]
    assert await both.libraries.environment_of(B) == "own-2" and await both.libraries.environment_of(C) == "shared-3"
    await both.libraries.all_are_known(gone_for_sure=True)
    assert [one["id"] for one in (await both.libraries.overview())["modules"]] == ["a", "new"]
    assert sorted((await both.environments())[1]) == ["own-4", "shared-3"]
    with database.read() as session:
        assert session.get(ModuleLibraries, B) is None


# A daemon, with a user's module that needs a library

USES = """
import sys
from mycodo.module import Input, ModuleError

MODULE = {{
    "kind": "input", "id": "{name}", "name": "Uses", "period": 0.1,
    "measurements": [{{"channel": 0, "kind": "temperature", "unit": "celsius"}}],
    "dependencies": [{{"pip": "{library}", "version": "{versions}", "imports": "{imports}"}}],
    "options": [{{"id": "low", "type": "number", "label": "Low", "default": 1}}],
}}

class Uses(Input):
    @classmethod
    def validate(cls, options):
        import {imports}
        if options.low > float({imports}.VERSION): raise ModuleError("Low is above the version of the library")
    def setup(self):
        import {imports}
        self.library = {imports}
        self.log.info(f"Its Python is in {{sys.prefix}}")
    def measure(self): return {{0: float(self.library.VERSION)}}
"""


async def activated(daemon, module, **options):
    """A device of a module, added and active. While the module's libraries are installed it can't be added:
    that's said, and it's tried again."""
    until = time.monotonic() + 120
    while True:
        try:
            device = await asyncio.to_thread(daemon.devices.add, "input", module, options=options)
            break
        except CantCheck as error:
            assert "are being installed" in str(error) and time.monotonic() < until, error
            await asyncio.sleep(0.2)
    await asyncio.to_thread(daemon.devices.update, device.id, enabled=True)
    await daemon.reload(device.id)
    await eventually(lambda: (status := daemon.status_of(device.id)) is not None and status.last_values, 120)
    return device


@pytest.fixture
def uses(tmp_path):
    def uses(name="uses", library="one", versions=""):
        folder = tmp_path / "mine"
        folder.mkdir(exist_ok=True)
        imports = library.replace("-", "_")
        text = USES.format(name=name, library=library, versions=versions, imports=imports)
        (folder / f"{name}.py").write_text(text)

    return uses


async def test_a_users_module_runs_with_the_libraries_it_declares(begin, uses, installs, database):
    uses(versions="==1.5")
    uses("other", "two", "==2.5")
    uses("third", "two")
    uses("wrong", "one", "1.2")
    daemon = await begin()
    await were_read(daemon)
    assert "says how it compares" in " ".join(str(one) for found in daemon.registry.problems.values() for one in found)
    device = await activated(daemon, "uses")
    other = await activated(daemon, "other")
    third = await activated(daemon, "third")
    assert daemon.status_of(device.id).last_values == {0: 1.5} and daemon.status_of(other.id).last_values == {0: 2.5}
    # Its check of options has them too
    with pytest.raises(InvalidOptions, match="Low is above the version of the library"):
        await asyncio.to_thread(daemon.devices.update, device.id, options={"low": 2})
    overview = await daemon.libraries.overview()
    assert [one["libraries"] for one in overview["environments"]] == [["one==1.5", "two==2.5"]]
    built = builds(database)

    # At the next start nothing is installed: each has what it had
    daemon = await begin()
    for one in (device, other, third):
        await measures(daemon, one)
    assert daemon.status_of(device.id).last_values == {0: 1.5}
    await were_read(daemon)
    assert builds(database) == built

    # A module changes what it needs, and what another one needs now can't be installed
    uses(versions="==3.0")
    uses("third", "breaks")
    daemon = await begin()
    await were_read(daemon)
    await eventually(lambda: (status := daemon.status_of(device.id)) and status.last_values == {0: 3.0}, 20)
    await measures(daemon, other)
    assert daemon.status_of(other.id).last_values == {0: 2.5}
    await eventually(lambda: (status := daemon.status_of(third.id)) is not None and status.state == ERROR, 20)
    message = daemon.status_of(third.id).message
    assert "The libraries it needs couldn't be installed" in message and "Failed to build `breaks`" in message
    # Its options can't be looked at by it either, and that's said
    with pytest.raises(CantCheck, match="couldn't be installed"):
        await asyncio.to_thread(daemon.devices.add, "input", "third")
    await daemon.stop()
    # Its file as it was: it runs again, with what it had
    uses("third", "two")
    daemon = await begin()
    await were_read(daemon)
    await measures(daemon, third)
    assert daemon.status_of(third.id).last_values == {0: 2.5}


def said_by(daemon, device):
    return " ".join(line["message"] for line in daemon.device_log.lines(device.id))


async def test_libraries_over_the_control_api(begin, uses, installs, database):
    uses(versions="==1.5")
    uses("other", "two", "==2.5")
    daemon = await begin()
    await were_read(daemon)
    device, other = await activated(daemon, "uses"), await activated(daemon, "other")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(create_api(daemon)), base_url="http://daemon") as api:

        async def post(path, **sent):
            answer = await api.post(f"/libraries/{path}", json=sent)
            said = answer.json()
            if "error" in said:
                return answer.status_code, said["error"]
            # With what's done after it for nobody: the shared ones without what no module needs any more
            await daemon.libraries.idle()
            said = (await api.get("/libraries")).json()
            return answer.status_code, {(one["kind"], one["id"]): one for one in said["modules"]}

        overview = (await api.get("/libraries")).json()
        assert overview["can_install"] and overview["python"] == python_version() and overview["index"] == {}
        assert [(one["id"], one["environment"]) for one in overview["modules"]] == [
            ("other", "shared-2"),
            ("uses", "shared-2"),
        ]
        assert "environments/shared-2/venv" in said_by(daemon, other)

        # A module gets its own, and its device runs with them at once
        status, modules = await post("modules/input/other/choice", own=True)
        assert status == 200 and modules["input", "other"]["chose_own"]
        assert modules["input", "other"]["environment"] == "own-3"
        await measures(daemon, other)
        assert "environments/own-3/venv" in said_by(daemon, other)
        assert daemon.status_of(device.id).last_values == {0: 1.5}
        # What only it needed isn't in the shared ones any more. The device that runs with them goes on.
        assert modules["input", "uses"]["environment"] == "shared-4"
        assert (await daemon.libraries.overview())["environments"][0]["libraries"] == ["one==1.5"]
        status, modules = await post("modules/input/other/choice", own=False)
        assert status == 200 and modules["input", "other"]["environment"] == "shared-5"
        assert modules["input", "uses"]["environment"] == "shared-5"
        await measures(daemon, other)
        assert (await daemon.libraries.overview())["environments"][0]["libraries"] == ["one==1.5", "two==2.5"]
        assert (await post("modules/input/other/choice", own="yes"))[0] == 400
        assert (await post("modules/input/unknown/choice", own=True))[0] == 404
        status, why = await post("modules/input/probe/choice", own=True)
        assert status == 404 and "comes with Mycodo" in why

        # What's typed into Mycodo
        status, modules = await post("typed", libraries=["three>=1"])
        shared = modules["code", "typed"]["environment"]
        assert status == 200 and shared == "shared-6" and modules["input", "uses"]["environment"] == shared
        for libraries, expected in (
            (["three", "--index-url=http://example.com"], 400),
            ("three", 400),
            (["three", "nothing-fits"], 409),
            (["three", "breaks"], 502),
        ):
            status, why = await post("typed", libraries=libraries)
            assert status == expected and isinstance(why, str), (libraries, status, why)
        assert (await daemon.libraries.environment_of(TYPED)) == shared
        # What doesn't fit with the modules' is installed for it alone
        status, modules = await post("typed", libraries=["three", "two==9"])
        assert status == 200 and modules["code", "typed"]["doesnt_fit_shared"]
        assert modules["input", "other"]["environment"] == modules["input", "uses"]["environment"]

        # Tried again when a user asks
        status, modules = await post("modules/input/uses/again")
        assert status == 200 and modules["input", "uses"]["problem"] == ""
        assert (await post("modules/input/unknown/again"))[0] == 404

        # The versions of an environment found afresh, when a user asks: what no module needs any more goes,
        # and the devices of its modules run with the new one
        shared = modules["input", "uses"]["environment"]
        status, modules = await post(f"environments/{shared}/update")
        assert status == 200
        after = modules["input", "uses"]["environment"]
        assert modules["input", "other"]["environment"] == after
        has = {one["name"]: one["libraries"] for one in (await daemon.libraries.overview())["environments"]}
        assert has[after] == ["one==1.5", "two==2.5"]
        await measures(daemon, device)
        assert daemon.status_of(device.id).last_values == {0: 1.5}
        assert f"environments/{after}/venv" in said_by(daemon, device)
        status, why = await post("environments/shared-1/update")
        assert status == 404 and "no environment shared-1" in why
        # And the versions before it again
        status, modules = await post(f"environments/{after}/back")
        if after == shared:
            assert status == 409 and "its versions weren't updated" in modules
        else:
            assert status == 200 and modules["input", "uses"]["environment"] not in (shared, after)
            await measures(daemon, device)
        assert (await post("environments/shared-1/back"))[0] == 404
        # And all of it afresh, whatever the files of the one there are like
        has = (await api.get("/libraries")).json()["modules"]
        now = next(one["environment"] for one in has if one["id"] == "uses")
        assert (await post(f"environments/{now}/update", compare="no"))[0] == 400
        status, modules = await post(f"environments/{now}/update", compare=False)
        assert status == 200 and modules["input", "uses"]["environment"] != now
        await measures(daemon, device)

        # Where they're fetched from
        index = {
            "default": "https://example.com/simple",
            "find_links": ["http://192.0.2.1/wheels/"],
            "only_these": True,
            "proxy": "http://192.0.2.2:3128",
            "system_certificates": True,
        }
        assert (await post("index", **index))[0] == 200
        assert (await api.get("/libraries")).json()["index"] == index
        # A proxy's password is kept and never given back. What's given back keeps it when it's sent again.
        secret = {**index, "proxy": "http://someone:secret@192.0.2.2:3128"}
        shown = {**index, "proxy": "http://someone@192.0.2.2:3128"}
        for sent in (secret, shown):
            assert (await post("index", **sent))[0] == 200
            answer = await api.get("/libraries")
            assert answer.json()["index"] == shown and "secret" not in answer.text
            with database.read() as session:
                assert session.get(Setting, "libraries.index").value == secret
        assert (await post("index", **index))[0] == 200
        with database.read() as session:
            assert session.get(Setting, "libraries.index").value == index
        for wrong in (
            {"find_links": ["/home/someone/wheels"]},
            {"find_links": "https://example.com"},
            {"default": "https://example.com/a b"},
            {"default": "--find-links=/"},
            {"only_these": True},
            {"proxy": "192.0.2.2:3128"},
            {"proxy": "file:///etc/passwd"},
            {"system_certificates": "yes"},
            {"more": 1},
        ):
            status, why = await post("index", **wrong)
            assert status == 400 and isinstance(why, str), wrong
        assert (await post("index"))[0] == 200 and (await api.get("/libraries")).json()["index"] == {}


async def test_without_the_service_there_are_no_libraries(daemon):
    await daemon.start()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(create_api(daemon)), base_url="http://daemon") as api:
        assert (await api.get("/libraries")).status_code == 404
        assert (await api.post("/libraries/typed", json={"libraries": ["one"]})).status_code == 404
        assert (await api.post("/libraries/index", json={})).status_code == 404


@pytest.mark.skipif("MYCODO_TEST_MODULES_SOCKET" not in os.environ, reason="The service for modules isn't set up here")
async def test_with_the_service_as_systemd_runs_it_and_uv_itself(database, store, tmp_path, uses):
    """All of it together: files of a user, the daemon, the service with its users, uv, and libraries from an
    address. Each module's device runs with the versions its file asks for."""
    path = os.environ["MYCODO_TEST_MODULES_SOCKET"]
    packages = tmp_path / "packages"
    packages.mkdir()
    for version in ("1.0", "2.0"):
        wheel(packages, "plain-library", version)
    wheel(packages, "second-library", "1.0")
    uses("uses", "plain-library", ">=1")
    uses("other", "plain-library", "==1.0")
    uses("third", "plain-library")
    uses("fourth", "second-library")

    async def started():
        daemon = Daemon(database, Registry(), store, modules_socket=path, user_files=tmp_path / "mine")
        await daemon.start()
        return daemon

    with served(packages) as address:
        with database.write() as session:
            session.add(Setting(key=deciding.INDEX, value={"find_links": [address], "only_these": True}))
        daemon = await started()
        try:
            if not (await daemon.libraries.overview())["can_install"]:
                pytest.skip("The service has no uv")
            await were_read(daemon)
            # Nothing is installed before a device needs it
            assert (await daemon.libraries.overview())["environments"] == []
            devices = {name: await activated(daemon, name) for name in ("uses", "other", "third", "fourth")}
            values = {name: daemon.status_of(device.id).last_values[0] for name, device in devices.items()}
            # The first one needed decided the version that's shared. One of them can't have that one.
            overview = await daemon.libraries.overview()
            has = {one["id"]: one for one in overview["modules"]}
            assert values == {"uses": 2.0, "other": 1.0, "third": 2.0, "fourth": 1.0}
            assert has["other"]["doesnt_fit_shared"] and not has["other"]["environment"].startswith("shared")
            # The last one brought a library into the shared one: that was built beside the one there was,
            # compared with it and tried, and the others have it from then on
            assert has["uses"]["environment"] == has["third"]["environment"] == has["fourth"]["environment"]
            shared = next(one for one in overview["environments"] if one["shared"])
            assert shared["libraries"] == ["plain-library==2.0", "second-library==1.0"]
            assert all(one["ready"] for one in overview["environments"])
            before = {one["name"]: one["libraries"] for one in overview["environments"]}

            # Another start: nothing changes, and nothing is fetched (the address is closed)
            await daemon.stop()
            with database.write() as session:
                session.get(Setting, deciding.INDEX).value = {"find_links": ["http://127.0.0.1:9/"], "only_these": True}
            daemon = await started()
            await were_read(daemon)
            for name, device in devices.items():
                await measures(daemon, device)
                assert daemon.status_of(device.id).last_values[0] == values[name]
            overview = await daemon.libraries.overview()
            assert {one["name"]: one["libraries"] for one in overview["environments"]} == before
        finally:
            await daemon.stop()
            # Leave nothing in the service: it removes what a daemon without environments doesn't list
            with database.write() as session:
                for row in [*session.scalars(select(ModuleLibraries)), *session.scalars(select(Environment))]:
                    session.delete(row)
            last = Both(database, path)
            try:
                assert (await last.modules.about())["environments"] == []
            finally:
                await last.close()
