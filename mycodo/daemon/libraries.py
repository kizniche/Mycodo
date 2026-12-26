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

On the daemon's loop only.
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from sqlalchemy import select

from mycodo.db import Database, Environment, ModuleLibraries, Setting
from mycodo.isolation import wire
from mycodo.isolation.libraries import LibraryError, needs_of, pin, requirement
from mycodo.isolation.service import Modules, Process, ServiceError
from mycodo.module import ModuleError
from mycodo.text import sound

logger = logging.getLogger("mycodo.libraries")

T = TypeVar("T")

Key = tuple[str, str]
# All the Python that's typed into Mycodo, as one module
TYPED: Key = ("code", "typed")
# Not a module: what's done once all of them are known
KNOWN: Key = ("libraries", "known")
# Seconds that finding versions and building an environment can take: a small computer compiles for long
FIND_TIMEOUT, BUILD_TIMEOUT = 900.0, 3600.0
# The settings: where libraries are fetched from when that isn't PyPI, and the number the last environment has
INDEX, LAST = "libraries.index", "libraries.last"
# Characters of a reason that are kept for a module's page: all that the service keeps of what uv said
WHY_MOST = 8000
# Seconds after which libraries that couldn't be had are tried again, when the module is to be started
AGAIN_AFTER = 300.0


class LibrariesError(ModuleError):
    """A module's libraries can't be had: its page says why."""


class NoLibraries(LibrariesError):
    """Nothing installs libraries on this system."""


class DontFit(LibrariesError):
    """There are no versions that fit all that's needed together."""


@dataclass(frozen=True)
class Has:
    """What's kept for a module."""

    needs: tuple[str, ...] = ()
    choice: str | None = None
    environment: str | None = None
    conflict: bool = False
    problem: str = ""


@dataclass(frozen=True)
class Built:
    """What's kept of an environment."""

    name: str
    shared: bool
    pins: tuple[str, ...]
    python: str


@dataclass(frozen=True)
class State:
    modules: Mapping[Key, Has]
    environments: Mapping[str, Built]
    index: Mapping[str, Any]


def checked_index(given: Any) -> dict[str, Any]:
    """Where libraries are fetched from, when that isn't PyPI, as it's kept. Raises LibraryError.

    ``default`` is one address in place of PyPI, ``extra`` are addresses beside it, ``find_links`` are pages or
    folders on a web server that list files, and ``only_these`` says that nothing but ``find_links`` is used.
    """
    if not isinstance(given, Mapping) or not set(given) <= {"default", "extra", "find_links", "only_these"}:
        raise LibraryError("It can have default, extra, find_links and only_these")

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
    if not isinstance(given.get("only_these", False), bool):
        raise LibraryError("only_these is true or false")
    if given.get("only_these"):
        if "find_links" not in index:
            raise LibraryError("only_these needs find_links: there would be nowhere to fetch from")
        index["only_these"] = True
    return index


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
        # Environments that nothing has any more, and that the service still has: a module can still run with one
        self._retired: set[str] = set()
        # Environments that couldn't be built again, with why: not tried for every module that has one
        self._not_again: dict[str, str] = {}
        self._began = False
        # Modules whose libraries couldn't be decided, as the service couldn't be asked, with why: nothing is
        # kept of that, and it's tried again whenever one of them is to be started
        self._undecided: dict[Key, str] = {}
        self._closed = False

    # For the daemon

    async def names(self) -> list[str]:
        """The environments there are, for the service: it removes the others."""
        state = await self._state()
        return sorted(state.environments)

    def begin(self) -> None:
        """Mycodo starts: what's typed into Mycodo has its libraries as they were. The users' modules are
        looked after as each is known."""
        self._again[TYPED] = lambda: self._decide(TYPED, self._settle_typed)
        self._again[TYPED]()

    def look_after(self, key: Key, declaration: Mapping[str, Any]) -> "asyncio.Future[None]":
        """A module is there, new, changed or as it was: have the libraries ready that it declares. Returns
        what's done when they are, or when it's known why not: ``environment_of`` says which."""
        self._again[key] = lambda: self.look_after(key, declaration)
        try:
            needs, own = needs_of(declaration)
        except LibraryError as error:
            why = f"Its dependencies: {error}"
            return self._decide(key, lambda: self._note(key, None, why))
        return self._decide(key, lambda: self._settle(key, needs, own))

    def all_are_known(self, gone_for_sure: bool) -> "asyncio.Future[None]":
        """Every file of the users was read, so the modules that were looked after are all there are.

        :param gone_for_sure: every file could be used, so a module that isn't among them was removed: what's
            kept for it goes. Else one of those that couldn't be used may be it, and it keeps what it has.
        """
        there = set(self._again)

        async def forget() -> None:
            if gone_for_sure:
                await self._in_database(_keep_only, self._database, there)

        return self._decide(KNOWN, forget)

    async def environment_of(self, key: Key) -> str | None:
        """The environment a module is started with. None: it needs none. Waits while that's being decided.
        Raises LibrariesError when its libraries can't be had: that's tried again here, after a while."""
        if (pending := self._pending.get(key)) is not None:
            await asyncio.shield(pending)
        has = (await self._state()).modules.get(key)
        long_ago = asyncio.get_running_loop().time() - self._decided_at.get(key, 0.0) >= AGAIN_AFTER
        if key in self._again and (key in self._undecided or (has is not None and has.problem and long_ago)):
            self._not_again.clear()
            await self._again[key]()
            has = (await self._state()).modules.get(key)
        if key in self._undecided:
            raise LibrariesError(f"Its libraries couldn't be looked at. {self._undecided[key]}")
        if has is None:
            return None
        if has.problem:
            raise LibrariesError(has.problem)
        return has.environment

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
        await self._again[key]()

    async def choose(self, key: Key, declaration: Mapping[str, Any], own: bool) -> None:
        """A user's choice for a module: an environment of its own, or the shared one again. Raises DontFit
        when it asks for the shared one and what it needs doesn't fit there: it keeps its own then."""
        needs, asks = needs_of(declaration)
        if not own and asks:
            raise LibrariesError("The module's file asks for libraries of its own, so it has them")
        await self._decide(key, lambda: self._settle(key, needs, own, chosen="own" if own else "shared"), raises=True)

    async def set_typed(self, libraries: Sequence[str]) -> None:
        """The libraries for the Python that's typed into Mycodo. Raises LibraryError for what isn't one, and
        LibrariesError when they can't be had: what there was stays as it is then."""
        needs = sorted({requirement(one) for one in libraries})
        await self._decide(TYPED, lambda: self._settle(TYPED, needs, False, strict=True), raises=True)

    async def set_index(self, given: Any) -> dict[str, Any]:
        """Where libraries are fetched from, from now on: what's installed stays as it is. Raises LibraryError."""
        index = checked_index(given)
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
        everyone = {**{key: Has() for key in self._pending if key != KNOWN}, **state.modules}
        return {
            "python": about["python"],
            "can_install": bool(about["uv"]),
            "problem": about.get("problem", ""),
            "index": dict(state.index),
            "environments": [
                {
                    "name": built.name,
                    "shared": built.shared,
                    "libraries": list(built.pins),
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
                    "problem": has.problem,
                    "pending": (kind, module_id) in self._pending,
                }
                for (kind, module_id), has in sorted(everyone.items())
            ],
        }

    async def close(self) -> None:
        """Mycodo stops: nothing is installed from here on, and what was being installed is ended."""
        self._closed = True
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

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
                    try:
                        await do()
                    finally:
                        self._decided_at[key] = loop.time()
                    self._undecided.pop(key, None)
                    await self._tidy()
                if not outcome.done():
                    outcome.set_result(None)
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
        self, key: Key, needs: list[str], own: bool, chosen: str | None = None, strict: bool = False
    ) -> None:
        """
        :param own: the module's file asks for an environment of its own
        :param chosen: what a user just chose for it, ``own`` or ``shared``
        :param strict: when its libraries can't be had, nothing is changed and the reason is raised. Else the
            reason is kept for the module's page, and the module isn't started until it's tried again.

        A module that needs what it needed, and has it, is never looked up anywhere: that takes no network.
        Raises ServiceError when the service can't be asked: nothing is kept of that.
        """
        state = await self._state()
        has = state.modules.get(key, Has())
        choice = has.choice if chosen is None else ("own" if chosen == "own" else None)
        wants_own = own or choice == "own"
        if not needs:
            # Nothing to install: it runs with Python's own library, as a module with none always has
            await self._keep(key, Has((), choice), has)
            return
        try:
            about = await self._service()
            current = state.environments.get(has.environment or "")
            usable = current is not None and self._is_ready(current, about)
            # With a problem too: what's kept then is what it had before, which its environment has
            if current is not None and tuple(needs) == has.needs:
                stays_for_conflict = has.conflict and chosen is None
                if current.shared != wants_own or (not current.shared and not wants_own and stays_for_conflict):
                    if not usable:
                        # The same versions again: the system's Python is another now, or what was built is gone
                        await self._build_again(state, current, about)
                    await self._keep(key, Has(has.needs, choice, has.environment, has.conflict), has)
                    return
            if wants_own:
                await self._give_its_own(key, needs, choice, has, conflict=False)
            else:
                await self._share(state, key, needs, choice, has, falls_back=chosen is None, about=about)
        except LibrariesError as error:
            if strict or chosen is not None:
                raise
            await self._note(key, has, sound(f"The libraries it needs couldn't be installed. {error}")[:WHY_MOST])

    async def _settle_typed(self) -> None:
        """What's typed into Mycodo, with the libraries it has: only built again where that's needed."""
        has = (await self._state()).modules.get(TYPED)
        if has is not None:
            await self._settle(TYPED, list(has.needs), False)

    async def _share(
        self,
        state: State,
        key: Key,
        needs: list[str],
        choice: str | None,
        has: Has,
        falls_back: bool,
        about: Mapping[str, Any],
    ) -> None:
        """Put a module's libraries into the shared environment, beside what the others there have.

        :param falls_back: when they don't fit, the module gets an environment of its own. Else that's raised.
        """
        shared = next((built for built in state.environments.values() if built.shared), None)
        if shared is not None and not self._is_ready(shared, about):
            await self._build_again(state, shared, about)
        # Also of modules that aren't there now, or that can't be started: until it's known that they're gone
        others = sorted(
            {
                one
                for other, theirs in state.modules.items()
                if other != key and shared is not None and theirs.environment == shared.name
                for one in theirs.needs
            }
        )
        everything = sorted({*others, *needs})
        try:
            try:
                # Every version as it is, where that fits
                pins = await self._find(everything, shared.pins if shared is not None else (), state.index)
            except DontFit:
                if shared is None:
                    raise
                # What the others have stays exactly as it is. What nobody else needs can change or go.
                kept = await self._find(others, shared.pins, state.index) if others else []
                pins = await self._find(everything, kept, state.index)
        except DontFit as error:
            if not others:
                # Nothing of anyone else's is in the way
                raise
            if not falls_back:
                raise DontFit(f"What it needs doesn't fit with what the other modules use: {error}") from None
            logger.info("%s %s gets libraries of its own: %s", *key, error)
            await self._give_its_own(key, needs, choice, has, conflict=True)
            return
        if shared is not None and set(pins) <= set(shared.pins):
            # All there already
            await self._keep(key, Has(tuple(needs), choice, shared.name, False), has)
            return
        name = await self._build(pins, shared=True, index=state.index, python=about["python"])
        await self._in_database(_move_to_shared, self._database, key, Has(tuple(needs), choice, name, False), name)

    async def _give_its_own(self, key: Key, needs: list[str], choice: str | None, has: Has, conflict: bool) -> None:
        """Have an environment that only this module has: the one it has, when that still fits, or a new one.
        The versions it has in one of its own stay where they still fit."""
        state = await self._state()
        about = await self._service()
        own = state.environments.get(has.environment or "")
        if own is not None and own.shared:
            own = None
        kept = list(own.pins) if own is not None else []
        try:
            pins = await self._find(needs, kept, state.index)
        except DontFit:
            if not kept:
                raise
            # It changed what it needs, so its own versions can change
            pins = await self._find(needs, [], state.index)
        if own is not None and set(pins) == set(own.pins) and self._is_ready(own, about):
            name = own.name
        else:
            name = await self._build(pins, shared=False, index=state.index, python=about["python"])
        await self._keep(key, Has(tuple(needs), choice, name, conflict), has)

    async def _note(self, key: Key, has: Has | None, problem: str) -> None:
        """Keep why a module's libraries can't be had. It isn't started until that's tried again. What it had
        before stays as it was, so the versions it had are the ones it gets when it can."""
        if has is None:
            has = (await self._state()).modules.get(key, Has())
        logger.warning("The libraries of %s %s can't be had: %s", *key, problem)
        await self._keep(key, Has(has.needs, has.choice, has.environment, has.conflict, problem), None)

    # The service's part

    async def _service(self) -> dict[str, Any]:
        self._asked = True
        if self._about is None:
            self._about = await self._modules.about()
            if not self._about.get("uv"):
                raise LibrariesError("uv, which installs them, isn't there in this installation of Mycodo")
        return self._about

    @staticmethod
    def _is_ready(built: Built, about: Mapping[str, Any]) -> bool:
        return built.name in about["environments"] and built.python == about["python"]

    async def _find(self, needs: Sequence[str], kept: Sequence[str], index: Mapping[str, Any]) -> list[str]:
        """The exact versions that fit what's needed, with those that are kept as they are. Raises DontFit."""
        if not needs:
            return []
        process = await self._modules.finding()
        try:
            said = await self._ask(
                process,
                {"do": "resolve", "requirements": list(needs), "constraints": list(kept), "index": dict(index)},
                FIND_TIMEOUT,
                "Finding the versions that fit",
            )
        finally:
            await self._end(process)
        if "pins" not in said:
            why = sound(str(said.get("failed", "It said nothing")))
            # As uv says it when nothing fits: anything else is a failure, such as no network
            raise (DontFit if "no solution found" in why.lower() else LibrariesError)(why)
        try:
            return sorted({pin(one) for one in said["pins"]})
        except (LibraryError, TypeError) as error:
            raise LibrariesError(f"What was found isn't a list of versions: {error}") from None

    async def _build(self, pins: Sequence[str], shared: bool, index: Mapping[str, Any], python: str) -> str:
        """Build an environment beside those there are. Returns its name. Nothing uses it yet."""
        name = await self._in_database(_add, self._database, shared, list(pins))
        try:
            await self._build_as(name, pins, index)
        except BaseException:
            await asyncio.shield(self._give_up(name))
            raise
        await self._in_database(_built_for, self._database, name, python)
        return name

    async def _build_again(self, state: State, built: Built, about: Mapping[str, Any]) -> None:
        """The same versions under the same name, where what was built can't be used any more."""
        if built.name in self._not_again:
            raise LibrariesError(self._not_again[built.name])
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

    async def _build_as(self, name: str, pins: Sequence[str], index: Mapping[str, Any]) -> None:
        process = await self._modules.building(name)
        try:
            said = await self._ask(
                process, {"do": "build", "pins": list(pins), "index": dict(index)}, BUILD_TIMEOUT, "Installing them"
            )
            if said.get("built") is not True:
                raise LibrariesError(sound(str(said.get("failed", "It said nothing"))))
            await self._modules.seal(name)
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
        with contextlib.suppress(ModuleError):
            await asyncio.shield(self._modules.end(process))

    @staticmethod
    async def _ask(process: Process, message: Mapping[str, Any], seconds: float, what: str) -> dict[str, Any]:
        """One thing asked of a process that installs libraries, and its answer."""
        writer: asyncio.StreamWriter | None = None
        try:
            async with asyncio.timeout(seconds):
                reader, writer = await asyncio.open_unix_connection(sock=process.connection)
                writer.write(wire.pack(message, wire.MOST_TO_A_MODULE))
                await writer.drain()
                header = await reader.readexactly(wire.HEADER.size)
                return wire.unpack(await reader.readexactly(wire.length(header)))
        except TimeoutError:
            raise LibrariesError(f"{what} didn't finish in {seconds / 60:.0f} minutes") from None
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
                tuple(row.needs or ()), row.choice, row.environment, bool(row.conflict), row.problem or ""
            )
            for row in session.scalars(select(ModuleLibraries))
        }
        environments = {
            row.name: Built(row.name, bool(row.shared), tuple(row.pins or ()), row.python or "")
            for row in session.scalars(select(Environment))
        }
        index = session.get(Setting, INDEX)
        return State(modules, environments, dict(index.value) if index and isinstance(index.value, dict) else {})


def _write_index(database: Database, index: Mapping[str, Any]) -> None:
    with database.write() as session:
        row = session.get(Setting, INDEX)
        if row is None:
            session.add(Setting(key=INDEX, value=dict(index)))
        else:
            row.value = dict(index)


def _write(database: Database, key: Key, has: Has) -> None:
    with database.write() as session:
        _set(session, key, has)


def _set(session: Any, key: Key, has: Has) -> None:
    row = session.get(ModuleLibraries, key)
    if row is None:
        row = ModuleLibraries(kind=key[0], module_id=key[1])
        session.add(row)
    row.needs, row.choice, row.environment = list(has.needs), has.choice, has.environment
    row.conflict, row.problem = has.conflict, has.problem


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
            old.shared = False
        new.shared = True
        _set(session, key, has)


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


def _keep_only(database: Database, there: set[Key]) -> None:
    """Forget the modules that aren't there any more."""
    with database.write() as session:
        for row in session.scalars(select(ModuleLibraries)):
            if (row.kind, row.module_id) not in there:
                session.delete(row)
