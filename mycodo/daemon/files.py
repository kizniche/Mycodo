"""The module files of users: read in a process of their own, one that has no device and is over at once.

What a file declares is all the daemon needs of it, and it's kept (``mycodo.registry.kept``): a file that's
as it was isn't run again when Mycodo starts. New and changed ones are read while the devices that don't
need them run already.

The same kind of process has a module check its options, and convert those an older version of it saved.
"""

import asyncio
import contextlib
import importlib.metadata
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from mycodo.isolation import wire
from mycodo.isolation.service import Modules, Process
from mycodo.module import ModuleError
from mycodo.module.loading import ModuleLoadError, Problem, read_file
from mycodo.registry import LoadedModule, Registry, kept
from mycodo.registry import options as option_tools
from mycodo.registry.loader import check, digest
from mycodo.registry.registry import module_files

logger = logging.getLogger(__name__)

# The modules of installed Python packages are registered under this name
ENTRY_POINT_GROUP = "mycodo.modules"
# Files read at the same time, and the seconds one has. One that didn't make it has more, alone.
AT_ONCE, READ_TIMEOUT, READ_ALONE_TIMEOUT = 4, 10.0, 60.0
# Seconds a module's own check of its options has, with loading its file
CHECK_TIMEOUT = 10.0
# Bytes and messages such a process can send in all: what it prints is among them
BYTES_MOST, MESSAGES_MOST = 8 * 1024 * 1024, 2000
# Bytes of a message that take long enough to read that it isn't done on the loop
LONG = 16384
# Seconds that why a process ended is waited for
WHY_TIMEOUT = 2.0
NOT_HERE = "Modules that aren't Mycodo's own can't be run on this system"
STOPPING = "Mycodo is stopping"
CHANGED = "Its file has changed since Mycodo read it: restart Mycodo to use it as it is now"


class NotDone(ModuleError):
    """It isn't known whether anything is wrong with a file or with options: no process could be had to look, or
    it took too long, or it ended."""


@dataclass(frozen=True)
class File:
    path: Path
    text: str
    digest: str

    @property
    def where(self) -> str:
        return str(self.path)


class _Line:
    """The connection to such a process. It's asked one thing after another, and asks for nothing itself."""

    def __init__(self, process: Process, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._process, self._reader, self._writer = process, reader, writer
        self._number = self._bytes = self._messages = 0

    async def ask(self, **message: Any) -> Any:
        """Have it do something. Raises what's wrong with the file or what the module raised, and NotDone."""
        self._number += 1
        self._writer.write(wire.pack({"id": self._number, **message}, wire.MOST_TO_A_MODULE))
        try:
            await self._writer.drain()
            while True:
                said = await self._next()
                if said.get("done") == self._number:
                    break
                if "tell" not in said:
                    raise wire.WireError("it asked for something")
        except (asyncio.IncompleteReadError, OSError):
            why = "Its process ended"
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(WHY_TIMEOUT):
                    why = await asyncio.shield(self._process.ended)
            raise NotDone(why) from None
        except (wire.WireError, ValueError, TypeError) as error:
            raise NotDone(f"Its process sent something that makes no sense: {str(error)[:200]}") from None
        if "problems" in said:
            raise ModuleLoadError("", _problems(said["problems"]))
        if "error" in said:
            raise wire.error_of_a_module(said["error"])
        return said.get("value")

    async def _next(self) -> dict[str, Any]:
        size = wire.length(await self._reader.readexactly(wire.HEADER.size))
        self._bytes, self._messages = self._bytes + size, self._messages + 1
        if self._bytes > BYTES_MOST or self._messages > MESSAGES_MOST:
            raise wire.WireError("too much of it")
        body = await self._reader.readexactly(size)
        return wire.unpack(body) if size < LONG else await asyncio.to_thread(wire.unpack, body)


class UserFiles:
    """The module files in the folder for them, and what's read of them."""

    def __init__(self, registry: Registry, modules: Modules | None, folder: Path | None, kept_in: Path | None) -> None:
        """
        :param modules: the service that has a process for each. None: there's none on this system
        :param folder: where the users' files are
        :param kept_in: the file for what was read of them
        """
        self._registry, self._modules, self._folder, self._kept_in = registry, modules, folder, kept_in
        # What's kept of each file from now on, and the ones that are still to be read
        self._read: dict[str, dict[str, Any]] = {}
        self.unread: list[File] = []
        # The ends of processes, which go on when nobody waits any more
        self._ending: set[asyncio.Task[None]] = set()
        # The time that each process in use has, and how many convert options at once
        self._limits: set[asyncio.Timeout] = set()
        self._closed = False
        self._converting = asyncio.Semaphore(AT_ONCE)

    def close(self) -> None:
        """Mycodo stops: nothing waits any longer for what a user's module is still doing, and nothing begins."""
        self._closed = True
        for limit in self._limits:
            limit.reschedule(asyncio.get_running_loop().time())

    # Reading them

    def take_known(self) -> None:
        """Add the modules whose files are as they were when they were read last. The others are ``unread``
        from now. For a thread."""
        known = kept.read(self._kept_in, same_versions=True) if self._kept_in is not None else {}
        try:
            paths = module_files(self._folder) if self._folder is not None and self._folder.is_dir() else []
        except OSError as error:
            logger.error("The folder of the users' modules can't be read: %s", error)
            paths = []
        for path in paths:
            where = str(path)
            try:
                text = read_file(path)
            except ModuleLoadError as error:
                self._add(where, _wrong(error.problems))
                continue
            file, before = File(path, text, digest(text)), known.get(where, {})
            # One with something wrong is read again: a library it needs can be there by now
            if before.get("digest") != file.digest or "problems" in before or self._add(where, before) is None:
                self._registry.problems.pop(where, None)
                self.unread.append(file)
        for entry_point in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
            problem = Problem("package", "Modules of installed packages aren't run by this version yet")
            self._add(f"{entry_point.name} = {entry_point.value}", _wrong([problem]))
        if not self.unread:
            self._keep()

    async def read_the_rest(self, added: Callable[[LoadedModule], Awaitable[None]] | None = None) -> None:
        """Read the files that are new or have changed.

        :param added: called for each module as soon as it's there. The others don't wait for what it does
        """
        files, room = list(self.unread), asyncio.Semaphore(AT_ONCE)
        telling: list[asyncio.Task[None]] = []

        async def one(file: File) -> dict[str, Any]:
            async with room:
                return await self._read_file(file, READ_TIMEOUT)

        async def tell(module: LoadedModule) -> None:
            assert added is not None
            try:
                await added(module)
            except Exception:
                logger.exception("The devices of %s couldn't be started", module.name)

        def take(file: File, read: dict[str, Any]) -> None:
            module = self._add(file.where, read)
            self.unread.remove(file)
            if module is not None and added is not None:
                telling.append(asyncio.create_task(tell(module), name=f"added-{module.id}"))

        reading = [asyncio.create_task(one(file), name=f"read-{file.path.name}") for file in files]
        try:
            late = []
            # Taken in their order: which of two with the same id is used doesn't depend on which was quicker
            for file, task in zip(files, reading, strict=True):
                try:
                    read = await task
                except NotDone:
                    late.append(file)
                else:
                    take(file, read)
            for file in late:
                try:
                    read = await self._read_file(file, READ_ALONE_TIMEOUT)
                except NotDone as error:
                    read = _wrong([Problem("file", str(error))])
                take(file, read)
            if files:
                await asyncio.to_thread(self._keep)
            await asyncio.gather(*telling)
        finally:
            for one_task in (*reading, *telling):
                one_task.cancel()
            await asyncio.gather(*reading, *telling, return_exceptions=True)

    async def _read_file(self, file: File, seconds: float) -> dict[str, Any]:
        """What's to be kept of a file: what it declares and its class's methods, or what's wrong with it."""
        try:
            async with self._process(seconds, "Loading its file") as line:
                declaration, methods = await self._load(line, file)
        except ModuleLoadError as error:
            return _wrong(error.problems)
        except NotDone:
            raise
        except Exception as error:
            # A mistake in its code that isn't the file's own way to fail
            return _wrong([Problem("file", f"The file fails when it's loaded: {error}")])
        return {"digest": file.digest, "declaration": declaration, "methods": methods}

    async def _load(self, line: _Line, file: File) -> tuple[Any, Any]:
        said = await line.ask(do="load", text=file.text, path=file.where)
        declaration = said.get("declaration") if isinstance(said, dict) else None
        # Its class is only looked for in what's right
        await asyncio.to_thread(check, declaration, self._registry.units, file.where)
        said = await line.ask(do="use")
        return declaration, said.get("methods") if isinstance(said, dict) else None

    def _add(self, where: str, read: dict[str, Any]) -> LoadedModule | None:
        module = self._registry.add_read(where, read)
        self._read[where] = read if module is not None else _wrong(self._registry.problems[where])
        if module is None and "digest" in read:
            logger.debug("%s was read, and can't be used", where)
        return module

    def _keep(self) -> None:
        for where, read in self._read.items():
            if "problems" in read:
                said = "; ".join(f"{field}: {message}" for field, message in read["problems"])
                logger.warning("A module can't be used: %s: %s", where, said)
        if self._kept_in is not None and (self._read or self._kept_in.exists()):
            kept.write(self._kept_in, self._read)

    # What a module does with options itself

    async def check_options(self, module: LoadedModule, options: BaseModel) -> None:
        """Have a module look at its options with its validate(). Raises what that raises, and NotDone."""
        async with self._module(module, "The module's check of its options") as line:
            await line.ask(do="check", options=option_tools.finished(options))

    async def upgrade_options(self, module: LoadedModule, version: int, options: Mapping[str, Any]) -> Any:
        """Have a module convert options that an older version of it saved. Raises what its upgrade_options()
        raises, and NotDone."""
        async with self._converting, self._module(module, "Converting the options") as line:
            return await line.ask(do="check", options=dict(options), version=version)

    @contextlib.asynccontextmanager
    async def _module(self, module: LoadedModule, what: str) -> AsyncIterator[_Line]:
        """A process that has a module's class."""
        assert module.path is not None
        async with self._process(CHECK_TIMEOUT, what) as line:
            try:
                text = await asyncio.to_thread(read_file, module.path)
            except ModuleLoadError as error:
                raise NotDone(str(error)) from None
            if digest(text) != module.digest:
                raise NotDone(CHANGED)
            await self._load(line, File(module.path, text, module.digest))
            yield line

    @contextlib.asynccontextmanager
    async def _process(self, seconds: float, what: str) -> AsyncIterator[_Line]:
        """A process for one thing, which has so long for all of it."""
        if self._modules is None:
            raise NotDone(NOT_HERE)
        if self._closed:
            raise NotDone(STOPPING)
        try:
            process = await self._modules.start()
        except ModuleError as error:
            raise NotDone(str(error)) from None
        writer: asyncio.StreamWriter | None = None
        limit = asyncio.timeout(0 if self._closed else seconds)
        self._limits.add(limit)
        try:
            async with limit:
                reader, writer = await asyncio.open_unix_connection(sock=process.connection)
                yield _Line(process, reader, writer)
        except TimeoutError:
            if self._closed:
                raise NotDone(STOPPING) from None
            raise NotDone(f"{what} didn't finish in {seconds:g} seconds") from None
        finally:
            self._limits.discard(limit)
            if writer is not None:
                writer.transport.abort()
            else:
                process.connection.close()
            ending = asyncio.create_task(self._end(process))
            self._ending.add(ending)
            ending.add_done_callback(self._ending.discard)

    async def _end(self, process: Process) -> None:
        assert self._modules is not None
        try:
            await self._modules.end(process)
        except ModuleError as error:
            logger.warning("A process that read a module's file couldn't be ended: %s", error)


def _wrong(problems: list[Problem]) -> dict[str, Any]:
    return {"problems": [[problem.field, problem.message] for problem in problems]}


def _problems(sent: Any) -> list[Problem]:
    try:
        found = [Problem(str(field)[:200], str(message)[: wire.SAID_MOST]) for field, message in sent][:100]
    except (TypeError, ValueError):
        found = []
    return found or [Problem("file", "It can't be used, and its process didn't say why")]
