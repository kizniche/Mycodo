"""Which libraries each of the users' modules runs with.

The service for modules builds the environments (``mycodo.isolation.libraries``). Here it's decided which
versions go into which, and the database keeps that:

- Mycodo's own libraries are never among them, and a user's never go into Mycodo's.
- Users' modules share one environment as long as what they need fits together.
- A module that's added or changed and doesn't fit gets one of its own. No module that's already there gets
  another version of anything for it.
- A module's file can ask for its own (``"environment": "own"``), and a user can choose it. Back to the
  shared one it goes when the user asks and it fits.
- All Python that's typed into Mycodo counts as one module, with the libraries an Admin gives it.
- The exact versions are kept, so an upgrade of Mycodo changes none, and a new Python gets the same again.
- A change is built beside what there is, and used only once it's there.
- A module with its own only because it didn't fit goes back to the shared one when it changes itself and
  fits then. A module moves only when it changes itself or a user asks, never because another one did.

Libraries are installed when a module is first needed: when a device of it is to be started, or its options
are to be checked. A file that no device uses has nothing installed for it. When Mycodo starts, nothing is found
or installed for any module: one that needs what it needed and has it, or needs nothing, is started without
waiting for anything that's installed for another.

Before modules move to a new shared environment, it's tried: a process that has it imports what the modules
that are there name as theirs. With E as the one before, the service also refuses one in which a file of a
library that E has in the same version is another. If either fails, the module that brought the change gets
its own, and the others keep what they have.

On the daemon's loop only.
"""

import asyncio
import contextlib
import dataclasses
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from sqlalchemy import select

from mycodo.db import Database, Environment, ModuleLibraries, Setting
from mycodo.isolation import wire
from mycodo.isolation.libraries import (
    SEAL_REFUSALS,
    LibraryError,
    name_of,
    needs_of,
    pin,
    proxy,
    requirement,
    system_package,
)
from mycodo.isolation.service import Modules, Process, Refused, ServiceError
from mycodo.module import ModuleError
from mycodo.text import sound

logger = logging.getLogger("mycodo.libraries")

T = TypeVar("T")

Key = tuple[str, str]
# All the Python that's typed into Mycodo, as one module
TYPED: Key = ("code", "typed")
# Not a module: what's done once all of them are known
KNOWN: Key = ("libraries", "known")
SLIM: Key = ("libraries", "slim")
# Seconds that finding versions and building an environment can take: a small computer compiles for long
FIND_TIMEOUT, BUILD_TIMEOUT = 900.0, 3600.0
# Seconds that a process has to find the libraries of a new shared environment and import what modules use
TRY_FIRST, TRY_EACH = 30.0, 30.0
# Seconds that a check of options waits for libraries, before it says that they're being installed
SHORT_WAIT = 3.0
# The settings: where libraries are fetched from when that isn't PyPI, and the number the last environment has
INDEX, LAST = "libraries.index", "libraries.last"
# The shared environment can have what no module needs any more, and that's still to be taken out: true.
# Or why it can't be taken out, when that's nothing that passes: it's not tried again by itself then.
SURPLUS = "libraries.surplus"
# Characters of a reason that are kept for a module's page: all that the service keeps of what uv said
WHY_MOST = 8000
# Seconds after which libraries that couldn't be had are tried again, when the module is to be started
AGAIN_AFTER = 300.0
# Twice as long after each time it fails again, and never sooner than a few times what the try took: one that
# takes most of an hour to fail isn't what the system does from then on. At most this long.
AGAIN_TOOK, AGAIN_MOST = 3.0, 86400.0


class LibrariesError(ModuleError):
    """A module's libraries can't be had: its page says why."""


class NoLibraries(LibrariesError):
    """Nothing installs libraries on this system."""


class DontFit(LibrariesError):
    """There are no versions that fit all that's needed together."""


class Unusable(LibrariesError):
    """What was installed can't be used by the modules it's for, or can't be let stand."""


class NoSuchEnvironment(LibrariesError, LookupError):
    """No module has an environment of that name."""


class NothingBefore(LibrariesError):
    """An environment's versions were never updated, so there are none to go back to."""


def again_after(failures: int, took: float) -> float:
    """How long after libraries couldn't be had they're tried again by themselves, in seconds.

    :param failures: how often they couldn't be had, one after the other
    :param took: how long the last try took
    """
    first = max(AGAIN_AFTER, AGAIN_TOOK * took)
    return float(min(AGAIN_MOST, first * 2 ** min(max(failures, 1) - 1, 30)))


def without_password(address: str) -> str:
    """The address of a proxy as it's shown: without the password it can have."""
    scheme, separator, rest = address.partition("://")
    who, at, host = rest.rpartition("@")
    name = who.partition(":")[0]
    return f"{scheme}{separator}{name + '@' if name else ''}{host}" if at else address


class Installing(LibrariesError):
    """A module's libraries are being installed, and whoever asked doesn't wait for that."""


@dataclass(frozen=True)
class Has:
    """What's kept for a module."""

    needs: tuple[str, ...] = ()
    choice: str | None = None
    environment: str | None = None
    conflict: bool = False
    problem: str = ""
    # The packages of the system's that it uses for Python (apt dependencies such as python3-picamera2): the
    # versions the system has of what those are and need hold for it
    system: tuple[str, ...] = ()
    # Why it has an environment of its own that neither its file nor a user asked for
    why: str = ""


@dataclass(frozen=True)
class Built:
    """What's kept of an environment."""

    name: str
    shared: bool
    pins: tuple[str, ...]
    python: str
    # The versions of the one it took the place of when a user asked for newer ones: to go back to
    before: tuple[str, ...] | None = None


@dataclass(frozen=True)
class State:
    modules: Mapping[Key, Has]
    environments: Mapping[str, Built]
    index: Mapping[str, Any]
    # The shared environment can have what no module needs any more
    surplus: bool = False
    # Why that can't be taken out, when it was tried and what was built without it can't be used
    surplus_stays: str = ""


def checked_index(given: Any) -> dict[str, Any]:
    """Where libraries are fetched from, when that isn't PyPI, as it's kept. Raises LibraryError.

    ``default`` is one address in place of PyPI, ``extra`` are addresses beside it, ``find_links`` are pages or
    folders on a web server that list files, and ``only_these`` says that nothing but ``find_links`` is used.
    ``proxy`` is a proxy that everything is fetched through, and ``system_certificates`` says that the
    certificates the system trusts are the ones that count, as behind a proxy that looks into what's fetched.

    A proxy's address can have a password in it. It's given to the process that installs, in which a library's
    own code can run while it's built.
    """
    known = {"default", "extra", "find_links", "only_these", "proxy", "system_certificates"}
    if not isinstance(given, Mapping) or not set(given) <= known:
        raise LibraryError(f"It can have {', '.join(sorted(known))}")

    def address(value: Any) -> str:
        if not isinstance(value, str) or len(value) > 2000 or any(ord(letter) <= 32 for letter in value.strip()):
            raise LibraryError(f"{str(value)[:100]!r} isn't an address")
        if not value.strip().startswith(("https://", "http://")):
            raise LibraryError(f"{value.strip()[:100]!r} isn't an address that starts with https:// or http://")
        return value.strip()

    index: dict[str, Any] = {}
    if given.get("default"):
        index["default"] = address(given["default"])
    for name in ("extra", "find_links"):
        values = given.get(name) or []
        if not isinstance(values, list) or len(values) > 20:
            raise LibraryError(f"{name} is a list of at most 20 addresses")
        if values:
            index[name] = [address(value) for value in values]
    for name in ("only_these", "system_certificates"):
        if not isinstance(given.get(name, False), bool):
            raise LibraryError(f"{name} is true or false")
    if given.get("system_certificates"):
        index["system_certificates"] = True
    if given.get("proxy"):
        index["proxy"] = proxy(given["proxy"])
    if given.get("only_these"):
        if "find_links" not in index:
            raise LibraryError("only_these needs find_links: there would be nowhere to fetch from")
        index["only_these"] = True
    return index


def system_of(declaration: Mapping[str, Any]) -> tuple[str, ...]:
    """The packages of the system's that a module names and that are libraries for Python (python3-...). Another
    package, such as i2c-tools, has nothing to do with which versions are installed."""
    named = (one.get("apt") for one in declaration.get("dependencies", ()) if isinstance(one, Mapping))
    found = set()
    for name in named:
        if isinstance(name, str) and name.strip().startswith("python3-"):
            with contextlib.suppress(LibraryError):
                found.add(system_package(name))
    return tuple(sorted(found))


def imports_of(declaration: Mapping[str, Any]) -> tuple[str, ...]:
    """What a module says it imports of its libraries: names that can be imported, and nothing else."""
    named = (one.get("imports") for one in declaration.get("dependencies", ()) if isinstance(one, Mapping))
    return tuple(
        sorted(
            {
                name
                for name in named
                if isinstance(name, str) and len(name) <= 200 and all(part.isidentifier() for part in name.split("."))
            }
        )
    )


class Libraries:
    def __init__(self, database: Database, modules: Modules) -> None:
        self._database, self._modules = database, modules
        # One decision at a time: each changes what the next one starts from
        self._deciding = asyncio.Lock()
        # Modules whose libraries are being decided: whoever starts one waits for it
        self._pending: dict[Key, asyncio.Future[None]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        # What the service said of itself, for one decision, and whether it was asked in this one
        self._about: dict[str, Any] | None = None
        self._asked = False
        # How each module's libraries are decided again, and when they last were: to try again by itself
        self._again: dict[Key, Callable[[], asyncio.Future[None]]] = {}
        self._decided_at: dict[Key, float] = {}
        # How often each module's libraries couldn't be had, one time after the other, and how long the last
        # try took: it's tried again by itself after longer each time
        self._failures: dict[Key, int] = {}
        self._took: dict[Key, float] = {}
        # What each module's file said it needs when it was last read: one that says something else is new
        self._declared: dict[Key, Any] = {}
        # Environments that nothing has any more, and that the service still has: a module can still run with one
        self._retired: set[str] = set()
        # Environments that couldn't be built again, with why: not tried for every module that has one
        self._not_again: dict[str, str] = {}
        self._began = False
        # Modules whose libraries couldn't be decided, as the service couldn't be asked, with why: nothing is
        # kept of that, and it's tried again whenever one of them is to be started
        self._undecided: dict[Key, str] = {}
        # Modules whose libraries are decided when one is first needed: nothing was installed for it yet, or
        # it changed, or what it had couldn't be had. Nothing is found or installed before.
        self._waiting: set[Key] = set()
        # Modules that need no library, as they are now: they're started without a look at anything
        self._nothing: set[Key] = set()
        # The shared environment can have what nobody needs any more: looked at once the decision is over
        self._surplus = False
        # Processes that are being ended
        self._ending: set[asyncio.Future[None]] = set()
        # What each module that's there names as the libraries it imports
        self._imports: dict[Key, tuple[str, ...]] = {}
        self._closed = False

    # For the daemon

    async def names(self) -> list[str]:
        """The environments there are, for the service: it removes the others."""
        state = await self._state()
        return sorted(state.environments)

    def begin(self) -> None:
        """Mycodo starts: what's typed into Mycodo has its libraries as they were, when they're there. The
        users' modules are looked after as each is known."""
        self._again[TYPED] = lambda: self._decide(TYPED, self._settle_typed)
        self._glance(TYPED, None)

    def look_after(self, key: Key, declaration: Mapping[str, Any], now: bool = False) -> "asyncio.Future[None]":
        """A module is there, new, changed or as it was. Nothing is found or installed for it here: that's
        done when it's first needed, by ``environment_of``. One that's as it was, and has what it had, is known
        to be so after this, without waiting for anything that's installed for another module.

        :param now: it's needed: its libraries are installed now

        Returns what's done when that is, or when it's known why not: ``environment_of`` says which.
        """
        self._again[key] = lambda: self.look_after(key, declaration, now=True)
        self._imports[key] = imports_of(declaration)
        try:
            needs, own = needs_of(declaration)
        except LibraryError as error:
            self._nothing.discard(key)
            why = f"Its dependencies: {error}"
            self._is_declared(key, why)
            return self._decide(key, lambda: self._note(key, None, why))
        system = system_of(declaration)
        self._is_declared(key, (needs, own, system))
        if needs:
            self._nothing.discard(key)
        else:
            self._nothing.add(key)
        if now:
            return self._decide(key, lambda: self._settle(key, needs, own, system))
        return self._glance(key, (needs, own, system))

    def _is_declared(self, key: Key, declared: Any) -> None:
        """What a module's file says it needs, as it was just read. A file that says something else than
        before is tried without regard to how often the one before failed."""
        if self._declared.get(key, declared) != declared:
            self._failures.pop(key, None)
        self._declared[key] = declared

    def _glance(self, key: Key, declared: tuple[list[str], bool, tuple[str, ...]] | None) -> "asyncio.Future[None]":
        """See whether a module has what it needs, as it is now, without its turn among the decisions: so it
        never waits behind what's found or installed for another. If it doesn't, that's decided when the module
        is first needed.

        :param declared: what it needs, whether its file asks for an environment of its own, and the system's
            packages it names. None: what's kept for it is what it needs, as for what's typed into Mycodo.
        """
        loop = asyncio.get_running_loop()
        before, done = self._pending.get(key), loop.create_future()
        outcome: asyncio.Future[None] = loop.create_future()
        if self._closed:
            self._waiting.add(key)
            outcome.set_result(None)
            return outcome
        self._pending[key] = done

        async def look() -> None:
            try:
                if before is not None:
                    await asyncio.shield(before)
                state = await self._state()
                has = state.modules.get(key)
                if declared is not None and not declared[0]:
                    self._waiting.discard(key)
                    if has is not None and has != Has((), has.choice):
                        # What's kept of the libraries it had goes, when it's this one's turn: nobody waits for it
                        needs, own, system = declared
                        self._decide(key, lambda: self._settle(key, needs, own, system))
                elif await self._has_what_it_needs(state, has, declared):
                    self._waiting.discard(key)
                else:
                    self._waiting.add(key)
            except asyncio.CancelledError:
                self._waiting.add(key)
                raise
            except Exception as error:
                # The service or the database can't be asked now: when the module is needed
                logger.debug("The libraries of %s %s are looked at when it's needed: %s", *key, error)
                self._waiting.add(key)
            finally:
                if self._pending.get(key) is done:
                    del self._pending[key]
                done.set_result(None)
                if not outcome.done():
                    outcome.set_result(None)

        task = loop.create_task(look(), name=f"libraries-glance-{key[0]}-{key[1]}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return outcome

    async def _has_what_it_needs(
        self, state: State, has: Has | None, declared: tuple[list[str], bool, tuple[str, ...]] | None
    ) -> bool:
        """Whether a module needs what it needed, and its environment is there for this Python."""
        if has is None:
            # What's typed in needs nothing then. A module with needs never had them installed.
            return declared is None
        needs, own, system = declared if declared is not None else (list(has.needs), False, has.system)
        if has.problem or tuple(needs) != has.needs or tuple(system) != has.system:
            return False
        if not needs:
            return True
        current = state.environments.get(has.environment or "")
        if current is None or not self._is_its_kind(current, has, own or has.choice == "own", None):
            return False
        return self._is_ready(current, await self._modules.about())

    @staticmethod
    def _is_its_kind(current: Built, has: Has, wants_own: bool, chosen: str | None) -> bool:
        """Whether the environment a module has is of the kind it's to have: the shared one, or one of its
        own. One that has its own because it didn't fit keeps that until it changes, or a user chooses."""
        stays_for_conflict = has.conflict and chosen is None
        return current.shared != wants_own or (not current.shared and not wants_own and stays_for_conflict)

    def all_are_known(self, gone_for_sure: bool) -> "asyncio.Future[None]":
        """Every file of the users was read, so the modules that were looked after are all there are.

        :param gone_for_sure: the folder was there, and every file in it could be used, so a module that isn't
            among them was removed: what's kept for it goes. Else one of those that couldn't be read or used
            may be it, and it keeps what it has.
        """
        there = set(self._again)

        async def forget() -> None:
            if gone_for_sure and await self._in_database(_keep_only, self._database, there):
                # What only they needed isn't needed in the shared one any more
                self._surplus = True
            if (await self._state()).surplus:
                # What couldn't be taken out when Mycodo last ran, as without a network
                self._surplus = True

        return self._decide(KNOWN, forget)

    async def environment_of(self, key: Key, wait: bool = True) -> str | None:
        """The environment a module is started with. None: it needs none. Its libraries are installed now if
        they never were, and this waits for that. Raises LibrariesError when they can't be had: that's tried
        again here, after a while.

        :param wait: False: for someone who can't wait for minutes. Raises Installing when it takes longer.
        """
        try:
            async with asyncio.timeout(None if wait else SHORT_WAIT):
                return await self._environment_of(key)
        except TimeoutError:
            raise Installing("Its libraries are being installed: this can be done once they are") from None

    async def _environment_of(self, key: Key) -> str | None:
        if key in self._nothing:
            # Whatever is kept of what it once needed, and whatever else is being installed
            return None
        if (pending := self._pending.get(key)) is not None:
            await asyncio.shield(pending)
        has = (await self._state()).modules.get(key)
        long_ago = self._tried_again_in(key) <= 0
        unsettled = key in self._waiting or key in self._undecided or (has is not None and has.problem and long_ago)
        if key in self._again and unsettled:
            if key not in self._waiting:
                # Tried again after a while. Not for each of the modules that wait for the same environment.
                self._not_again.clear()
            # Whoever asked can stop waiting: it goes on all the same
            await asyncio.shield(self._again[key]())
            has = (await self._state()).modules.get(key)
        if key in self._undecided:
            raise LibrariesError(f"Its libraries couldn't be looked at. {self._undecided[key]}")
        if has is None:
            return None
        if has.problem:
            raise LibrariesError(has.problem)
        return has.environment

    def _tried_again_in(self, key: Key) -> float:
        """In how many seconds a module's libraries that couldn't be had are tried again by themselves."""
        after = again_after(self._failures.get(key, 1), self._took.get(key, 0.0))
        return self._decided_at.get(key, -after) + after - asyncio.get_running_loop().time()

    def is_waited_for(self, key: Key) -> bool:
        """Whether a module's libraries are being decided or installed now."""
        return key in self._pending

    def doubt(self, key: Key) -> None:
        """A module couldn't be started with the environment it has: look whether that's still there, and
        build it again if it isn't. Whoever starts the module next waits for that."""
        if key in self._again and key not in self._pending:
            self._again[key]()

    async def try_again(self, key: Key) -> None:
        """A user asks for a module's libraries to be tried again now."""
        if key not in self._again:
            raise LibrariesError("That module isn't there")
        self._not_again.clear()
        self._failures.pop(key, None)
        await self._again[key]()

    async def choose(self, key: Key, declaration: Mapping[str, Any], own: bool) -> None:
        """A user's choice for a module: an environment of its own, or the shared one again. Raises DontFit
        when it asks for the shared one and what it needs doesn't fit there: it keeps its own then."""
        needs, asks = needs_of(declaration)
        if not own and asks:
            raise LibrariesError("The module's file asks for libraries of its own, so it has them")
        system, chosen = system_of(declaration), "own" if own else "shared"
        self._failures.pop(key, None)
        await self._decide(key, lambda: self._settle(key, needs, own, system, chosen=chosen), raises=True)

    async def set_typed(self, libraries: Sequence[str]) -> None:
        """The libraries for the Python that's typed into Mycodo. Raises LibraryError for what isn't one, and
        LibrariesError when they can't be had: what there was stays as it is then."""
        needs = sorted({requirement(one) for one in libraries})
        if needs:
            self._nothing.discard(TYPED)
        await self._decide(TYPED, lambda: self._settle(TYPED, needs, False, (), strict=True), raises=True)

    async def update(self, name: str, compare: bool = True) -> list[Key]:
        """Find the versions for an environment afresh, as a user asks: the newest that fit what its modules
        need, where it had the ones from when it was first built. Built beside it, tried, and only then do its
        modules have it. The versions before are kept, for ``go_back``. Returns the modules whose libraries are
        others now. Raises LibrariesError: nothing has changed then.

        :param compare: False: the files of libraries that stay in their versions needn't be what they are in
            the environment now, and it's built also when no version changes. The way out of an environment
            in which one library changed another's file, so that nothing built since is like it. What its
            modules import is tried all the same.
        """
        return await self._replace(name, afresh=True, compare=compare)

    async def go_back(self, name: str) -> list[Key]:
        """Have the versions again that an environment's modules had before ``update``: a module can break
        with newer ones in a way that trying them didn't show. Built beside it and tried like any other, and
        the versions it leaves are kept in turn. Returns the modules whose libraries are others now. Raises
        LibrariesError: nothing has changed then.
        """
        return await self._replace(name, afresh=False)

    async def _replace(self, name: str, afresh: bool, compare: bool = True) -> list[Key]:
        moved: list[Key] = []

        async def replace() -> None:
            state, about = await self._state(), await self._service()
            built = state.environments.get(name)
            its = {key: has for key, has in state.modules.items() if has.environment == name}
            if built is None or not its:
                raise NoSuchEnvironment(f"There's no environment {name} that a module has")
            if afresh:
                needs = sorted({one for has in its.values() for one in has.needs})
                system = sorted({one for has in its.values() for one in has.system})
                pins = await self._find(needs, (), state.index, system)
            elif built.before is None:
                raise NothingBefore(f"Nothing is kept of what {name} had before: its versions weren't updated")
            else:
                # What its modules need now, which can be more or less than then, in the versions from before
                needs = sorted({one for has in its.values() for one in has.needs})
                system = sorted({one for has in its.values() for one in has.system})
                pins = await self._find(needs, built.before, state.index, system)
            is_ready, same = self._is_ready(built, about), set(pins) == set(built.pins)
            if same and is_ready and compare:
                return
            imports = sorted({one for key in its for one in self._imports.get(key, ())})
            # What stays in the same version has the same files, as for any change of a shared one. One that
            # isn't there any more has nothing to compare with.
            like = name if is_ready and compare else None
            new = await self._build(
                pins, built.shared, state.index, about["python"], like, tried=True, imports=imports, way_out=True
            )
            # In the same versions, built again for another Python or without comparing: what's gone back
            # to is what it was before they last changed
            before = list(built.pins) if not same else None if built.before is None else list(built.before)
            await self._in_database(_move_all, self._database, name, new, before)
            moved.extend(its)
            if built.shared and (state.surplus or state.surplus_stays):
                # Whatever was left over, or couldn't be taken out: looked at anew
                self._surplus = True

        await self._decide(("libraries", name), replace, raises=True)
        return moved

    async def set_index(self, given: Any) -> dict[str, Any]:
        """Where libraries are fetched from, from now on: what's installed stays as it is. Raises LibraryError."""
        index = checked_index(given)
        kept = (await self._state()).index.get("proxy")
        if isinstance(kept, str) and index.get("proxy") == without_password(kept):
            # As it was shown, which is without its password: the same one, and its password stays
            index["proxy"] = kept
        await self._in_database(_write_index, self._database, index)
        return index

    async def overview(self) -> dict[str, Any]:
        """Everything about users' libraries, for the page and the API."""
        state = await self._state()
        try:
            about = await self._modules.about()
        except ServiceError as error:
            about = {"python": "", "uv": False, "environments": [], "problem": str(error)}
        ready = set(about["environments"])
        # Also those that have nothing yet, and are waited for
        everyone = {**{key: Has() for key in self._pending if key[0] != "libraries"}, **state.modules}
        return {
            "python": about["python"],
            "can_install": bool(about["uv"]),
            "problem": about.get("problem", ""),
            # Why the shared environment keeps what no module needs any more, when it can't be built without
            # it. Not tried again until a module next leaves it or needs less.
            "surplus_stays": state.surplus_stays,
            # A proxy's password isn't shown. Given back as it's shown here, it stays as it is.
            "index": {
                name: without_password(value) if name == "proxy" and isinstance(value, str) else value
                for name, value in state.index.items()
            },
            # Those that nothing has any more, and that are there until what still runs with them has ended
            "old": sorted(self._retired & ready),
            "environments": [
                {
                    "name": built.name,
                    "shared": built.shared,
                    "libraries": list(built.pins),
                    # What it had before a user asked for newer versions, when that can be gone back to
                    "before": list(built.before) if built.before is not None else None,
                    "ready": built.name in ready and built.python == about["python"],
                    "modules": sorted(
                        [kind, module_id]
                        for (kind, module_id), has in state.modules.items()
                        if has.environment == built.name
                    ),
                }
                for built in sorted(state.environments.values(), key=lambda built: (not built.shared, built.name))
            ],
            "modules": [
                {
                    "kind": kind,
                    "id": module_id,
                    "needs": list(has.needs),
                    "chose_own": has.choice == "own",
                    "environment": has.environment,
                    "doesnt_fit_shared": has.conflict,
                    # Why it has its own, when neither its file nor a user asked for that
                    "own_because": has.why,
                    "problem": has.problem,
                    # In how many seconds that's tried again by itself. A user can ask for it sooner.
                    "tried_again_in": self._again_in((kind, module_id), has),
                    "system": list(has.system),
                    "pending": (kind, module_id) in self._pending,
                }
                for (kind, module_id), has in sorted(everyone.items())
            ],
        }

    def _again_in(self, key: Key, has: Has) -> int | None:
        if not has.problem or key not in self._again:
            return None
        # One that waits for its turn, or is new, is tried when a device of it is next started
        return 0 if key in self._waiting or key in self._pending else max(0, round(self._tried_again_in(key)))

    def stopping(self) -> None:
        """Mycodo stops: nothing is installed from here on, and whatever waits for libraries waits no longer.
        What was being installed is ended, without anything waiting for that here."""
        if not self._closed:
            self._closed = True
            # Once: what each does to end what it started isn't broken off
            for task in self._tasks:
                task.cancel()

    async def close(self) -> None:
        """Wait until what was being installed has ended. Before the service is let go of."""
        self.stopping()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await asyncio.gather(*self._ending, return_exceptions=True)

    async def idle(self) -> None:
        """Wait until nothing is being decided or installed, also of what's done after a decision."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            # One that has ended is taken out by a callback, which the loop has to get to. Waiting for what
            # has ended already doesn't let it run from Python 3.12 on, and this would never end.
            await asyncio.sleep(0)

    # One decision at a time

    def _decide(self, key: Key, do: Callable[[], Awaitable[None]], raises: bool = False) -> "asyncio.Future[None]":
        """Do something about a module's libraries when it's this one's turn. What's returned is done when it
        is. It only raises what went wrong when ``raises`` says so: else the module's page has it."""
        loop = asyncio.get_running_loop()
        before, done = self._pending.get(key), loop.create_future()
        outcome: asyncio.Future[None] = loop.create_future()
        if self._closed:
            self._undecided[key] = "Mycodo is stopping"
            self._fail(outcome, LibrariesError("Mycodo is stopping"), raises)
            return outcome
        self._pending[key] = done

        async def in_turn() -> None:
            try:
                if before is not None:
                    await asyncio.shield(before)
                async with self._deciding:
                    self._about, self._asked = None, False
                    if not self._began:
                        # What was being built when Mycodo last stopped
                        self._began = True
                        self._retired.update(await self._in_database(_remove_unbuilt, self._database))
                    began, failed = loop.time(), self._failures.get(key, 0)
                    try:
                        await do()
                    finally:
                        self._decided_at[key] = loop.time()
                        self._took[key] = loop.time() - began
                    if self._failures.get(key, 0) == failed:
                        # Nothing was kept of a failure: the next one is the first again
                        self._failures.pop(key, None)
                    self._undecided.pop(key, None)
                    await self._tidy()
                    if self._surplus and key != SLIM:
                        # Kept, so that it's taken out after another start when it can't be now
                        await self._in_database(_write_setting, self._database, SURPLUS, True)
                if not outcome.done():
                    outcome.set_result(None)
                if self._surplus and key != SLIM and not self._closed:
                    # After this one, and after whatever waits already: nobody waits for it
                    self._surplus = False
                    self._decide(SLIM, self._slim)
            except (LibrariesError, LibraryError) as error:
                # A user asked for something that can't be: what there was stays, and is decided
                self._undecided.pop(key, None)
                self._fail(outcome, error, raises)
            except ServiceError as error:
                # Nothing about the module itself: nothing is kept of it
                self._undecided[key] = str(error)
                self._fail(outcome, LibrariesError(str(error)), raises)
            except asyncio.CancelledError:
                self._undecided[key] = "Mycodo is stopping"
                outcome.cancel()
                raise
            except Exception as error:
                logger.exception("The libraries of %s %s couldn't be looked after", *key)
                self._undecided[key] = f"{type(error).__name__}: {error}"
                self._fail(outcome, LibrariesError(self._undecided[key]), raises)
            finally:
                if self._pending.get(key) is done:
                    del self._pending[key]
                done.set_result(None)

        task = loop.create_task(in_turn(), name=f"libraries-{key[0]}-{key[1]}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return outcome

    @staticmethod
    def _fail(outcome: "asyncio.Future[None]", error: Exception, raises: bool) -> None:
        if outcome.done():
            return
        if raises:
            outcome.set_exception(error)
            # Also when nobody waits for it any more
            outcome.add_done_callback(lambda one: one.cancelled() or one.exception())
        else:
            outcome.set_result(None)

    # Deciding

    async def _settle(
        self,
        key: Key,
        needs: list[str],
        own: bool,
        system: Sequence[str],
        chosen: str | None = None,
        strict: bool = False,
    ) -> None:
        """
        :param own: the module's file asks for an environment of its own
        :param system: the system's packages for Python that it names, whose versions hold for it
        :param chosen: what a user just chose for it, ``own`` or ``shared``
        :param strict: when its libraries can't be had, nothing is changed and the reason is raised. Else the
            reason is kept for the module's page, and the module isn't started until it's tried again.

        A module that needs what it needed, and has it, is never looked up anywhere: that takes no network,
        and nothing that installs. Raises ServiceError when the service can't be asked: nothing is kept of that.
        """
        self._waiting.discard(key)
        state = await self._state()
        has = state.modules.get(key, Has())
        choice = has.choice if chosen is None else ("own" if chosen == "own" else None)
        wants_own = own or choice == "own"
        current = state.environments.get(has.environment or "")
        if current is not None and current.shared and not needs:
            # It leaves the shared one, and what only it needed there
            self._surplus = True
        if not needs:
            # Nothing to install: it runs with Python's own library, as a module with none always has
            await self._keep(key, Has((), choice), has)
            return
        wanted = Has(tuple(needs), choice, None, False, "", tuple(system))
        try:
            about = await self._service()
            # With a problem too: what's kept then is what it had before, which its environment has
            as_it_was = current is not None and tuple(needs) == has.needs and tuple(system) == has.system
            if current is not None and as_it_was and self._is_its_kind(current, has, wants_own, chosen):
                if not self._is_ready(current, about):
                    # The same versions again: the system's Python is another now, or what was built is gone
                    try:
                        await self._build_again(state, current, about)
                    except LibrariesError as error:
                        if not current.shared or chosen is not None:
                            raise
                        # One library that can't be had any more doesn't stop every module that shares: each
                        # has its own, with the versions it had where they can be had
                        logger.warning("%s %s gets libraries of its own: %s", *key, error)
                        why = f"The libraries it shared with other modules couldn't be installed again. {error}"
                        await self._give_its_own(key, wanted, has, conflict=True, why=why)
                        return
                same = dataclasses.replace(wanted, environment=has.environment, conflict=has.conflict, why=has.why)
                await self._keep(key, same, has)
                return
            if wants_own:
                await self._give_its_own(key, wanted, has, conflict=False)
            else:
                await self._share(state, key, wanted, has, falls_back=chosen is None, about=about)
        except LibrariesError as error:
            if strict or chosen is not None:
                raise
            await self._note(key, has, sound(f"The libraries it needs couldn't be installed. {error}")[:WHY_MOST])

    async def _settle_typed(self) -> None:
        """What's typed into Mycodo, with the libraries it has: only built again where that's needed."""
        has = (await self._state()).modules.get(TYPED)
        if has is not None:
            await self._settle(TYPED, list(has.needs), False, has.system)

    async def _share(
        self, state: State, key: Key, wanted: Has, has: Has, falls_back: bool, about: Mapping[str, Any]
    ) -> None:
        """Put a module's libraries into the shared environment, beside what the others there have.

        :param wanted: what it needs, and what's chosen for it
        :param has: what's kept for it now
        :param falls_back: when they don't fit, the module gets an environment of its own. Else that's raised.
        """
        shared = next((built for built in state.environments.values() if built.shared), None)
        # Also modules that aren't there now, or that can't be started: until it's known that they're gone
        theirs = {
            other: one
            for other, one in state.modules.items()
            if other != key and shared is not None and one.environment == shared.name
        }
        others = sorted({need for one in theirs.values() for need in one.needs})
        everything = sorted({*others, *wanted.needs})
        system = sorted({*wanted.system, *(package for one in theirs.values() for package in one.system)})
        is_ready = shared is not None and self._is_ready(shared, about)
        try:
            if shared is not None and not is_ready and theirs:
                try:
                    await self._build_again(state, shared, about)
                except LibrariesError as error:
                    # What the others had can't be had again as it was: nothing to put this one's beside
                    raise Unusable(str(error)) from None
                is_ready = True
            try:
                # Every version as it is, where that fits
                pins = await self._find(everything, shared.pins if shared is not None else (), state.index, system)
            except DontFit:
                if shared is None:
                    raise
                # What the others have stays exactly as it is. What nobody else needs can change or go.
                kept = await self._find(others, shared.pins, state.index, system) if others else []
                pins = await self._find(everything, kept, state.index, system, all_kept=True)
            if shared is not None and set(pins) <= set(shared.pins):
                # All there already
                if set(pins) != set(shared.pins):
                    self._surplus = True
                await self._keep(key, dataclasses.replace(wanted, environment=shared.name), has)
                return
            imports = sorted({one for other in theirs for one in self._imports.get(other, ())})
            # One that isn't there any more, and that nobody else has, is nothing to compare with
            before = shared.name if shared is not None and is_ready else None
            # Tried whenever someone else will have it: a library can run code when it's only found, which no
            # module names
            name = await self._build(
                pins, True, state.index, about["python"], before, tried=bool(theirs), imports=imports
            )
        except (DontFit, Unusable) as error:
            if not theirs:
                # Nothing of anyone else's is in the way
                raise
            if not falls_back:
                raise type(error)(f"What it needs doesn't fit with what the other modules use: {error}") from None
            logger.info("%s %s gets libraries of its own: %s", *key, error)
            if isinstance(error, Unusable):
                why = f"It can't run with the libraries the other modules share. {error}"
            else:
                why = f"What it needs doesn't fit with what the other modules use. {error}"
            await self._give_its_own(key, wanted, has, conflict=True, why=why)
            return
        moved = dataclasses.replace(wanted, environment=name)
        await self._in_database(_move_to_shared, self._database, key, moved, name)

    async def _give_its_own(self, key: Key, wanted: Has, has: Has, conflict: bool, why: str = "") -> None:
        """Have an environment that only this module has: the one it has, when that still fits, or a new one.
        The versions it ran with stay where they still fit, also those it had in the shared one.

        :param conflict: neither its file nor a user asked for it, and ``why`` says why it has it
        """
        state = await self._state()
        about = await self._service()
        had = state.environments.get(has.environment or "")
        own = had if had is not None and not had.shared else None
        if had is not None and had.shared:
            # It leaves the shared one, and what only it needed there
            self._surplus = True
        kept = list(had.pins) if had is not None else []
        try:
            pins = await self._find(wanted.needs, kept, state.index, wanted.system)
        except DontFit:
            if not kept:
                raise
            # It changed what it needs, so its versions can change
            pins = await self._find(wanted.needs, [], state.index, wanted.system)
        if own is not None and set(pins) == set(own.pins) and self._is_ready(own, about):
            name = own.name
        else:
            name = await self._build(pins, False, state.index, about["python"])
        why = sound(why)[:WHY_MOST] if conflict else ""
        await self._keep(key, dataclasses.replace(wanted, environment=name, conflict=conflict, why=why), has)

    async def _slim(self) -> None:
        """Build the shared environment without what none of its modules needs any more, with every version
        that's needed kept as it is. A library that a module brought and that left with it would else be there
        for good, and whatever it runs when it's found with it.

        Nobody waits for this. If it can't be done now, such as without a network, it's kept that it's still
        to do: for when a module next leaves or needs less, and for when Mycodo next starts.
        """
        try:
            state, about = await self._state(), await self._service()
            shared = next((built for built in state.environments.values() if built.shared), None)
            its = {key: has for key, has in state.modules.items() if shared and has.environment == shared.name}
            if shared is not None and its:
                if not self._is_ready(shared, about):
                    # Once it's built again, for whichever module needs it first
                    return
                needs = sorted({one for has in its.values() for one in has.needs})
                system = sorted({one for has in its.values() for one in has.system})
                pins = await self._find(needs, shared.pins, state.index, system)
                if set(pins) < set(shared.pins):
                    imports = sorted({one for key in its for one in self._imports.get(key, ())})
                    name = await self._build(
                        pins, True, state.index, about["python"], shared.name, True, imports, way_out=True
                    )
                    before = list(shared.before) if shared.before is not None else None
                    await self._in_database(_move_all, self._database, shared.name, name, before)
                    logger.info("The shared libraries are %s now, without what no module needs any more", name)
            # Done, or nothing to do: one that nobody has goes by itself
            await self._in_database(_write_setting, self._database, SURPLUS, False)
        except (Unusable, DontFit) as error:
            # What was built without it can't be used, or nothing can be found without it: the same would
            # come of it at every start, with everything fetched and built for it each time
            logger.warning("What no module needs any more stays in the shared libraries: %s", error)
            await self._in_database(_write_setting, self._database, SURPLUS, sound(str(error))[:WHY_MOST])
        except LibrariesError as error:
            logger.info("What no module needs any more stays in the shared libraries for now: %s", error)

    async def _note(self, key: Key, has: Has | None, problem: str) -> None:
        """Keep why a module's libraries can't be had. It isn't started until that's tried again. What it had
        before stays as it was, so the versions it had are the ones it gets when it can."""
        if has is None:
            has = (await self._state()).modules.get(key, Has())
        logger.warning("The libraries of %s %s can't be had: %s", *key, problem)
        self._failures[key] = self._failures.get(key, 0) + 1
        await self._keep(key, dataclasses.replace(has, problem=problem), None)

    # The service's part

    async def _service(self) -> dict[str, Any]:
        """What the service says of itself, asked once in a decision."""
        self._asked = True
        if self._about is None:
            self._about = await self._modules.about()
        return self._about

    async def _can_install(self) -> None:
        """Raises LibrariesError when nothing installs on this system. What's installed is used all the same."""
        if not (await self._service()).get("uv"):
            raise LibrariesError("uv, which installs them, isn't there in this installation of Mycodo")

    @staticmethod
    def _is_ready(built: Built, about: Mapping[str, Any]) -> bool:
        return built.name in about["environments"] and built.python == about["python"]

    async def _find(
        self,
        needs: Sequence[str],
        kept: Sequence[str],
        index: Mapping[str, Any],
        system: Sequence[str],
        all_kept: bool = False,
    ) -> list[str]:
        """The exact versions that fit what's needed, with those that are kept as they are. Raises DontFit.

        :param system: packages of the system's for Python: the versions the system has of what they are, and
            of what those need, are kept too
        :param all_kept: everything that's kept is needed, and has to be among what's found

        What comes back is checked: it's from a process in which the libraries' own code can have run.
        """
        if not needs:
            return []
        await self._can_install()
        process = await self._modules.finding()
        asked = {"do": "resolve", "requirements": list(needs), "constraints": list(kept), "index": dict(index)}
        try:
            said = await self._ask(
                process, {**asked, "system": list(system)}, FIND_TIMEOUT, "Finding the versions that fit"
            )
        finally:
            await self._end(process)
        if "pins" not in said:
            why = sound(str(said.get("failed", "It said nothing")))
            if system:
                why = f"(The versions that {', '.join(system)} of the system's is for are kept.) {why}"
            # As uv says it when nothing fits: anything else is a failure, such as no network
            raise (DontFit if "no solution found" in why.lower() else LibrariesError)(why)
        try:
            pins = sorted({pin(one) for one in said["pins"]})
        except (LibraryError, TypeError) as error:
            raise LibrariesError(f"What was found isn't a list of versions: {error}") from None
        found = {name_of(one): one for one in pins}
        if len(found) != len(pins):
            raise LibrariesError("What was found has a library in two versions")
        for one in kept:
            has = found.get(name_of(one))
            if has is None and all_kept:
                # Building this would take from a module what it runs with
                raise DontFit(f"{one} is kept, and what was found has nothing of it")
            if has is not None and has != one:
                # Not an answer to what was asked
                raise LibrariesError(f"{one} is kept, and what was found has {has}")
        return pins

    async def _build(
        self,
        pins: Sequence[str],
        shared: bool,
        index: Mapping[str, Any],
        python: str,
        like: str | None = None,
        tried: bool = False,
        imports: Sequence[str] = (),
        way_out: bool = False,
    ) -> str:
        """Build an environment beside those there are. Returns its name. Nothing uses it yet.

        :param like: the environment it takes the place of: what both have of a library has to be the same files
        :param tried: modules that run now will have it: it's tried before it's said to be built
        :param imports: what those modules import, which is part of what's tried
        :param way_out: it has the libraries of the one it's like and no others, so when a file isn't the
            same, that one built afresh without comparing is the way out, and it's said. Not for a module
            that's being added: its library changed the file, or brings it too, and the same would come of
            it after that.

        Raises Unusable when it was built and can't be used.
        """
        name = await self._in_database(_add, self._database, shared, list(pins))
        try:
            await self._build_as(name, pins, index, like, way_out)
            if tried:
                await self._try(name, imports)
        except BaseException:
            await asyncio.shield(self._give_up(name))
            # Whatever the service has of it goes at the next tidying
            self._retired.add(name)
            raise
        await self._in_database(_built_for, self._database, name, python)
        return name

    async def _try(self, name: str, imports: Sequence[str]) -> None:
        """See that an environment can be used: a process that has it finds its libraries, which runs what
        they run when they're found, and imports what modules import. Raises Unusable.

        Large libraries take seconds each to import on a small computer, so each has its time.
        """
        process = await self._modules.start(environment=name)
        try:
            said = await self._ask(
                process,
                {"id": 1, "do": "try", "imports": list(imports)},
                TRY_FIRST + TRY_EACH * len(imports),
                "Loading them",
                answers=lambda said: said.get("done") == 1,
            )
        except LibrariesError as error:
            raise Unusable(f"With them, what modules use can't be loaded. {error}") from None
        finally:
            await self._end(process)
        if "error" in said:
            failed = said["error"]
            why = sound(str(failed.get("text", failed) if isinstance(failed, Mapping) else failed))
            raise Unusable(f"With them, what modules use can't be loaded. {why}")

    async def _build_again(self, state: State, built: Built, about: Mapping[str, Any]) -> None:
        """The same versions under the same name, where what was built can't be used any more."""
        if built.name in self._not_again:
            raise LibrariesError(self._not_again[built.name])
        await self._can_install()
        logger.info("The libraries %s are installed again for Python %s", built.name, about["python"])
        with contextlib.suppress(ServiceError):
            await self._modules.forget_environment(built.name)
        try:
            await self._build_as(built.name, built.pins, state.index)
        except LibrariesError as error:
            if built.python == about["python"]:
                why = f"They weren't there any more, and couldn't be installed again as they were: {error}"
            else:
                why = (
                    f"They were installed for Python {built.python}, and couldn't be installed again in "
                    f"the same versions for Python {about['python']}: {error}"
                )
            self._not_again[built.name] = why
            raise LibrariesError(self._not_again[built.name]) from None
        await self._in_database(_built_for, self._database, built.name, about["python"])
        self._about = None

    async def _build_as(
        self,
        name: str,
        pins: Sequence[str],
        index: Mapping[str, Any],
        like: str | None = None,
        way_out: bool = False,
    ) -> None:
        await self._can_install()
        process = await self._modules.building(name)
        try:
            said = await self._ask(
                process, {"do": "build", "pins": list(pins), "index": dict(index)}, BUILD_TIMEOUT, "Installing them"
            )
            if said.get("built") is not True:
                raise LibrariesError(sound(str(said.get("failed", "It said nothing"))))
            try:
                await self._modules.seal(name, like)
            except Refused as error:
                # It looked at what's there, and won't have modules run with it
                why = str(error)
                if like is not None and way_out and SEAL_REFUSALS[6] in why:
                    # One library changed another's file after both were there, and nothing built since is
                    # like it. Or two bring one file and one of them is in another version now: whose is
                    # there goes by the order they were installed in.
                    why += f". To have all of {like} installed afresh, update it without comparing"
                raise Unusable(why) from None
        except asyncio.CancelledError:
            # Mycodo stops, and doesn't wait for what's half built to be removed: the service removes what the
            # daemon doesn't name when it next starts
            raise
        except BaseException:
            with contextlib.suppress(ServiceError):
                await asyncio.shield(self._modules.forget_environment(name))
            raise
        finally:
            await self._end(process)
        self._about = None

    async def _give_up(self, name: str) -> None:
        with contextlib.suppress(Exception):
            await self._in_database(_remove, self._database, name)

    async def _end(self, process: Process) -> None:
        """End a process that had to do with libraries. It's ended also when whoever asked waits no longer."""
        ending = asyncio.ensure_future(self._modules.end(process))
        self._ending.add(ending)
        ending.add_done_callback(self._ended)
        with contextlib.suppress(ModuleError):
            await asyncio.shield(ending)

    def _ended(self, ending: "asyncio.Future[None]") -> None:
        self._ending.discard(ending)
        # Looked at also when nobody waits for it any more
        if not ending.cancelled():
            ending.exception()

    @staticmethod
    async def _ask(
        process: Process,
        message: Mapping[str, Any],
        seconds: float,
        what: str,
        answers: Callable[[Mapping[str, Any]], bool] = lambda said: True,
    ) -> dict[str, Any]:
        """One thing asked of a process that has to do with libraries, and its answer.

        :param answers: whether a message from it is the answer. The others are passed over, such as what a
            library printed.
        """
        writer: asyncio.StreamWriter | None = None
        try:
            async with asyncio.timeout(seconds):
                reader, writer = await asyncio.open_unix_connection(sock=process.connection)
                writer.write(wire.pack(message, wire.MOST_TO_A_MODULE))
                await writer.drain()
                while True:
                    header = await reader.readexactly(wire.HEADER.size)
                    said = wire.unpack(await reader.readexactly(wire.length(header)))
                    if answers(said):
                        return said
        except TimeoutError:
            took = f"{seconds / 60:.0f} minutes" if seconds >= 120 else f"{seconds:.0f} seconds"
            raise LibrariesError(f"{what} didn't finish in {took}") from None
        except (asyncio.IncompleteReadError, OSError):
            # The service says why it ended it, such as a disk that's nearly full
            why = ""
            with contextlib.suppress(TimeoutError, ModuleError):
                why = await asyncio.wait_for(asyncio.shield(process.ended), 5)
            raise LibrariesError(f"{what} was ended. {why}".strip()) from None
        except wire.WireError as error:
            raise LibrariesError(f"{what}: {error}") from None
        finally:
            if writer is not None:
                writer.transport.abort()
            else:
                process.connection.close()

    async def _tidy(self) -> None:
        """Forget the environments nothing has any more, and have the service remove them. One that a module
        still runs with stays there until that has ended: its devices have the new one when they next start."""
        self._retired.update(await self._in_database(_remove_unused, self._database))
        for name in sorted(self._retired):
            try:
                await self._modules.forget_environment(name)
            except ServiceError:
                # Still used, or the service isn't there: at the next time, or when Mycodo next starts
                continue
            self._retired.discard(name)

    # The database's part

    @staticmethod
    async def _in_database(call: Callable[..., T], *given: Any) -> T:
        # Not in the daemon's thread for the database: what waits there can be waiting for libraries
        return await asyncio.to_thread(call, *given)

    async def _state(self) -> State:
        state: State = await self._in_database(_read, self._database)
        return state

    async def _keep(self, key: Key, has: Has, before: Has | None) -> None:
        """
        :param before: what's kept for it now, when that's known: nothing is written that's there already
        """
        if has != before:
            await self._in_database(_write, self._database, key, has)


def _read(database: Database) -> State:
    with database.read() as session:
        modules = {
            (row.kind, row.module_id): Has(
                tuple(row.needs or ()),
                row.choice,
                row.environment,
                bool(row.conflict),
                row.problem or "",
                tuple(row.system or ()),
                row.own_because or "",
            )
            for row in session.scalars(select(ModuleLibraries))
        }
        environments = {
            row.name: Built(
                row.name,
                bool(row.shared),
                tuple(row.pins or ()),
                row.python or "",
                tuple(row.before) if row.before is not None else None,
            )
            for row in session.scalars(select(Environment))
        }
        index, surplus = session.get(Setting, INDEX), session.get(Setting, SURPLUS)
        return State(
            modules,
            environments,
            dict(index.value) if index and isinstance(index.value, dict) else {},
            surplus is not None and surplus.value is True,
            surplus.value if surplus is not None and isinstance(surplus.value, str) else "",
        )


def _write_index(database: Database, index: Mapping[str, Any]) -> None:
    with database.write() as session:
        row = session.get(Setting, INDEX)
        if row is None:
            session.add(Setting(key=INDEX, value=dict(index)))
        else:
            row.value = dict(index)


def _write_setting(database: Database, name: str, value: Any) -> None:
    """Keep a value under a name. Nothing is written when it's kept already."""
    with database.read() as session:
        row = session.get(Setting, name)
        if (row.value if row is not None else None) == value or (row is None and value is False):
            return
    with database.write() as session:
        row = session.get(Setting, name)
        if row is None:
            session.add(Setting(key=name, value=value))
        else:
            row.value = value


def _write(database: Database, key: Key, has: Has) -> None:
    with database.write() as session:
        _set(session, key, has)


def _set(session: Any, key: Key, has: Has) -> None:
    row = session.get(ModuleLibraries, key)
    if row is None:
        row = ModuleLibraries(kind=key[0], module_id=key[1])
        session.add(row)
    row.needs, row.choice, row.environment = list(has.needs), has.choice, has.environment
    row.conflict, row.problem, row.system = has.conflict, has.problem, list(has.system)
    row.own_because = has.why


def _add(database: Database, shared: bool, pins: list[str]) -> str:
    """A row for an environment that's about to be built. Returns its name, which none before it had."""
    with database.write() as session:
        last = session.get(Setting, LAST)
        if last is None:
            last = Setting(key=LAST, value=0)
            session.add(last)
        last.value = int(last.value) + 1
        name = f"{'shared' if shared else 'own'}-{last.value}"
        # Not the shared one yet: the one there is stays that until the modules move
        session.add(Environment(name=name, shared=False, pins=pins, python=""))
        return name


def _built_for(database: Database, name: str, python: str) -> None:
    with database.write() as session:
        row = session.get(Environment, name)
        if row is not None:
            row.python = python


def _move_to_shared(database: Database, key: Key, has: Has, name: str) -> None:
    """A new shared environment is built: every module that had the one before has this one from now on."""
    with database.write() as session:
        new = session.get(Environment, name)
        assert new is not None
        for old in session.scalars(select(Environment).where(Environment.shared, Environment.name != name)):
            for row in session.scalars(select(ModuleLibraries).where(ModuleLibraries.environment == old.name)):
                row.environment = name
            # What can be gone back to stays that
            old.shared, new.before = False, old.before
        new.shared = True
        _set(session, key, has)


def _move_all(database: Database, old: str, new: str, before: list[str] | None) -> None:
    """Every module that has one environment has another from now on, which is what the first was.

    :param before: the versions that are kept to go back to
    """
    with database.write() as session:
        was, now = session.get(Environment, old), session.get(Environment, new)
        assert was is not None and now is not None
        for row in session.scalars(select(ModuleLibraries).where(ModuleLibraries.environment == old)):
            row.environment = new
        now.shared, was.shared, now.before = was.shared, False, before


def _remove(database: Database, name: str) -> None:
    with database.write() as session:
        row = session.get(Environment, name)
        if row is not None:
            session.delete(row)


def _remove_unbuilt(database: Database) -> list[str]:
    """Environments whose build never finished. No module has one of them."""
    with database.write() as session:
        unbuilt = list(session.scalars(select(Environment).where(Environment.python == "")))
        for row in unbuilt:
            session.delete(row)
        return [row.name for row in unbuilt]


def _remove_unused(database: Database) -> list[str]:
    """Environments that no module has. Returns their names."""
    with database.write() as session:
        used = {row.environment for row in session.scalars(select(ModuleLibraries))}
        # One without a Python is being built
        unused = [row for row in session.scalars(select(Environment)) if row.name not in used and row.python]
        for row in unused:
            session.delete(row)
        return [row.name for row in unused]


def _keep_only(database: Database, there: set[Key]) -> bool:
    """Forget the modules that aren't there any more. Returns whether one of them had libraries."""
    with database.write() as session:
        gone = [row for row in session.scalars(select(ModuleLibraries)) if (row.kind, row.module_id) not in there]
        for row in gone:
            session.delete(row)
        return any(row.environment is not None for row in gone)
