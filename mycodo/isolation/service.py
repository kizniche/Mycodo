"""The daemon's end of the service that has a process for each module that isn't Mycodo's own (see ``host``).

It's connected to when a module is first started. When the connection is lost, whatever ended it, the
service has ended all its processes, and the next module that's started connects to a new one.
"""

import asyncio
import contextlib
import itertools
import json
import logging
import socket
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mycodo.admin.system import MODULES_SOCKET
from mycodo.module import ModuleError

logger = logging.getLogger(__name__)

SOCKET = MODULES_SOCKET
# Bytes of an order, and of an answer
MOST = 65536
# Seconds an order can take. Ending a process waits until nothing it started is left.
ORDER_TIMEOUT = 30.0
# Seconds for looking at all the files of an environment that was built, which the service gives up before
SEAL_TIMEOUT = 660.0
# A service that ends sooner than this after it was connected to is waited for, longer each time
SHORT_LIFE, WAIT_MOST = 60.0, 60.0
ENDED = "The service that runs users' modules ended"
STOPPING = "Mycodo is stopping"


class ServiceError(ModuleError):
    """The service can't be reached, or can't do it, with why."""


class Refused(ServiceError):
    """The service was asked, and says it won't do that, with why. Asking again gets the same answer."""


@dataclass(eq=False)
class Process:
    """A process that was started for a module: its number, the connection to it, and why it ended once it has."""

    number: int
    connection: socket.socket
    ended: "asyncio.Future[str]"
    service: "_Connection"


class Modules:
    """The service, from the daemon's side. On the daemon's loop only."""

    def __init__(
        self,
        path: Path,
        devices: Callable[[], Awaitable[Iterable[str]]],
        environments: Callable[[], Awaitable[Iterable[str]]] | None = None,
    ) -> None:
        """
        :param path: the service's socket
        :param devices: the IDs of all devices there are: the service forgets the others when it's connected to
        :param environments: the names of all environments for libraries there are, in the same way. None:
            the service keeps the ones it has
        """
        self._path, self._devices, self._environments = path, devices, environments
        self._connection: _Connection | None = None
        self._connecting = asyncio.Lock()
        # How often in a row it ended soon after it was connected to, and when it's tried again
        self._short_lives, self._not_before = 0, 0.0
        # Devices whose start nobody waits for any more, until what was started is ended again
        self._unwanted: dict[str, asyncio.Task[None]] = {}
        self._closed = False

    async def start(
        self, key: str | None = None, limits: Mapping[str, int] | None = None, environment: str | None = None
    ) -> Process:
        """Start a process.

        :param key: the device it's for: it has the same user and folder each time. None: for one thing
            that's done and over, with a user that's nobody's
        :param environment: the one that has its module's libraries
        """
        if key is not None and (before := self._unwanted.get(key)) is not None:
            await asyncio.shield(before)
        given: dict[str, Any] = {"key": key, "limits": dict(limits or {})}
        if environment is not None:
            given["environment"] = environment
        return await self._started("start", given, key)

    async def finding(self) -> Process:
        """Start a process that finds the versions of libraries that fit together, and does nothing else."""
        return await self._started("start", {"key": None, "libraries": True}, None)

    async def building(self, environment: str) -> Process:
        """Start the process that builds an environment, as a user that only this environment has. It's
        told which libraries on its connection, and ``seal`` makes what it built one to start modules with."""
        return await self._started("build", {"environment": environment}, None)

    async def seal(self, environment: str, like: str | None = None) -> None:
        """Make what was built an environment to start modules with. Refused when what's in it can't be let
        stand: a link that leads out of it, or anything that isn't a file or a folder of its own.

        :param like: the environment before it. Refused then too when a file of a library that both have in
            the same version isn't the same in both.
        """
        given = {"environment": environment} if like is None else {"environment": environment, "like": like}
        await (await self._connected()).order_within(SEAL_TIMEOUT, "seal", given)

    async def forget_environment(self, environment: str) -> None:
        """Remove an environment. Raises ServiceError while a module runs with it."""
        await (await self._connected()).order("forget", environment=environment)

    async def about(self) -> dict[str, Any]:
        """The Python that modules run with, whether libraries can be installed, and the environments that
        are ready."""
        said, _ = await (await self._connected()).order("about")
        return said

    async def _started(self, do: str, given: dict[str, Any], key: str | None) -> Process:
        starting = asyncio.ensure_future(self._start(do, given))
        try:
            return await asyncio.shield(starting)
        except asyncio.CancelledError:
            # It's started all the same, and nobody would end it
            ending = asyncio.ensure_future(self._end_unwanted(starting))
            if key is not None:
                self._unwanted[key] = ending
                ending.add_done_callback(lambda _: self._unwanted.pop(key, None))
            raise

    async def _start(self, do: str, given: dict[str, Any]) -> Process:
        service = await self._connected()
        said, handed = await service.order(do, **given)
        assert handed is not None
        return service.has(int(said["copy"]), handed)

    async def _end_unwanted(self, starting: "asyncio.Future[Process]") -> None:
        with contextlib.suppress(ServiceError):
            process = await starting
            process.connection.close()
            await self.end(process)

    async def end(self, process: Process) -> None:
        """End a process with everything it started. Returns once nothing of it runs any more."""
        if not process.service.lost:
            await process.service.order("end", copy=process.number)
        process.service.over(process.number)

    async def forget(self, key: str) -> None:
        """A device was deleted: what its module kept is deleted too. When the service isn't connected to, that's
        done the next time it is."""
        if self._connection is not None and not self._connection.lost:
            await self._connection.order("forget", key=key)

    def close(self) -> None:
        """The daemon stops: the service ends when its connection does."""
        self._closed = True
        if self._connection is not None:
            self._connection.lose()

    async def _connected(self) -> "_Connection":
        async with self._connecting:
            if self._closed:
                raise ServiceError(STOPPING)
            if self._connection is not None and not self._connection.lost:
                return self._connection
            loop = asyncio.get_running_loop()
            self._count_a_short_life(loop.time())
            if (wait := self._not_before - loop.time()) > 0:
                raise ServiceError(f"{ENDED} again and again: it's tried again in {wait:.0f} s")
            connection = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            connection.setblocking(False)
            try:
                async with asyncio.timeout(ORDER_TIMEOUT):
                    await loop.sock_connect(connection, str(self._path))
            except FileNotFoundError:
                connection.close()
                raise ServiceError(
                    f"The service that runs users' modules isn't set up on this system: there's no {self._path}"
                ) from None
            except OSError as error:
                # A TimeoutError is one too, and says nothing
                connection.close()
                raise ServiceError(
                    f"The service that runs users' modules can't be reached: {str(error) or 'it takes no connection'}"
                ) from None
            except BaseException:
                connection.close()
                raise
            if self._closed:
                # It stopped while this was connecting
                connection.close()
                raise ServiceError(STOPPING)
            self._connection = service = _Connection(connection)
            await self._say_which_there_are(service)
            return service

    def _count_a_short_life(self, now: float) -> None:
        last = self._connection
        if last is None:
            return
        self._connection = None
        self._short_lives = self._short_lives + 1 if last.lost_at - last.since < SHORT_LIFE else 0
        # At once after the first: it may have been stopped on purpose, or run out of memory for once
        if self._short_lives > 1:
            self._not_before = now + min(WAIT_MOST, 2.0 ** min(self._short_lives, 10))

    async def _say_which_there_are(self, service: "_Connection") -> None:
        try:
            known = {} if self._environments is None else {"environments": list(await self._environments())}
            if service.lost:
                # Also when the daemon stopped meanwhile: it has nothing any more to look the devices up in
                raise ServiceError(STOPPING if self._closed else ENDED)
            await service.order("only", keys=list(await self._devices()), **known)
        except ServiceError as error:
            if service.lost:
                raise
            # Only what deleted devices left stays until the next time
            logger.warning("What deleted devices' modules kept wasn't looked for: %s", error)


class _Connection:
    """One connection to the service."""

    def __init__(self, connection: socket.socket) -> None:
        self._socket, self._loop = connection, asyncio.get_running_loop()
        self.since, self.lost_at = self._loop.time(), 0.0
        self.lost = False
        self._numbers = itertools.count(1)
        self._answers: dict[int, asyncio.Future[tuple[dict[str, Any], socket.socket | None]]] = {}
        self._ended: dict[int, asyncio.Future[str]] = {}
        self._sending = asyncio.Lock()
        self._ending: set[asyncio.Task[Any]] = set()
        self._loop.add_reader(connection, self._read)

    async def order(self, do: str, **given: Any) -> tuple[dict[str, Any], socket.socket | None]:
        """Have the service do something. Returns its answer, with the connection that came with it."""
        return await self.order_within(ORDER_TIMEOUT, do, given)

    async def order_within(
        self, within: float, do: str, given: Mapping[str, Any]
    ) -> tuple[dict[str, Any], socket.socket | None]:
        """
        :param within: the seconds it has to answer
        """
        number = next(self._numbers)
        packed = json.dumps({"id": number, "do": do, **given}).encode("ascii")
        if len(packed) > MOST:
            raise ServiceError(f"An order of {len(packed) // 1024} kB is too long for the service")
        answer: asyncio.Future[tuple[dict[str, Any], socket.socket | None]] = self._loop.create_future()
        # Also when nobody waits for it any more
        answer.add_done_callback(lambda one: one.cancelled() or one.exception())
        self._answers[number] = answer
        try:
            async with asyncio.timeout(within):
                async with self._sending:
                    if self.lost:
                        raise ServiceError(ENDED)
                    await self._loop.sock_sendall(self._socket, packed)
                said, handed = await answer
        except TimeoutError:
            if not answer.done() or answer.cancelled():
                raise ServiceError("The service that runs users' modules didn't answer in time") from None
            # In the very moment its time was over
            said, handed = answer.result()
        except OSError:
            self.lose()
            raise ServiceError(ENDED) from None
        finally:
            self._answers.pop(number, None)
        if "refused" in said:
            raise Refused(str(said["refused"]))
        return said, handed

    def has(self, number: int, connection: socket.socket) -> Process:
        """A process that was started. It may have ended already."""
        ended = self._ended.setdefault(number, self._loop.create_future())
        if self.lost and not ended.done():
            ended.set_result(ENDED)
        return Process(number, connection, ended, self)

    def over(self, number: int) -> None:
        """Nothing of a process is left, and nobody asks why it ended any more."""
        self._ended.pop(number, None)

    def lose(self) -> None:
        """The connection is lost, or closed: nothing of the service's runs any more."""
        if self.lost:
            return
        self.lost, self.lost_at = True, self._loop.time()
        self._loop.remove_reader(self._socket)
        self._loop.remove_writer(self._socket)
        self._socket.close()
        for answer in self._answers.values():
            if not answer.done():
                answer.set_exception(ServiceError(ENDED))
        for ended in self._ended.values():
            if not ended.done():
                ended.set_result(ENDED)

    def _read(self) -> None:
        while not self.lost:
            try:
                # Not for the programs the daemon starts
                said, handed, _, _ = socket.recv_fds(self._socket, MOST, 4, socket.MSG_CMSG_CLOEXEC)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                said, handed = b"", []
            if not said:
                self.lose()
                return
            self._take(json.loads(said), [socket.socket(fileno=one) for one in handed])

    def _take(self, message: dict[str, Any], handed: list[socket.socket]) -> None:
        if "ended" in message:
            ended = self._ended.setdefault(int(message["ended"]), self._loop.create_future())
            if not ended.done():
                ended.set_result(str(message["why"]))
            return
        answer = self._answers.pop(int(message["id"]), None)
        if answer is not None and not answer.done():
            answer.set_result((message, handed[0] if handed else None))
            return
        for connection in handed:
            connection.close()
        if "copy" in message:
            # Started after all, when nobody waited for it any more
            ending = self._loop.create_task(self._end(int(message["copy"])))
            self._ending.add(ending)
            ending.add_done_callback(self._ending.discard)

    async def _end(self, number: int) -> None:
        with contextlib.suppress(ServiceError):
            await self.order("end", copy=number)
