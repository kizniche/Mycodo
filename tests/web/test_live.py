"""The live stream of an open page, with real servers and sockets: what's left when the browser is gone."""

import asyncio
import contextlib
import json
import sys

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from mycodo.web import devices as pages
from mycodo.web.daemon import DaemonClient

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Unix sockets")


class Servers:
    """A daemon that has news all the time, and a web server that passes it on as Mycodo's does."""

    def __init__(self, folder) -> None:
        self.folder, self.open, self.most = folder, 0, 0
        # Long enough for a Raspberry Pi with a hundred streams and other tests at the same time
        self.line = DaemonClient(folder / "daemon.sock", timeout=10)
        self.told = pages.Told()
        self._running = []

    async def _news(self):
        self.open += 1
        self.most = max(self.most, self.open)
        try:
            while True:
                yield "data: " + json.dumps({"type": "status", "device": "a"}) + "\n\n"
                await asyncio.sleep(0.2)
        finally:
            self.open -= 1

    async def __aenter__(self):
        daemon, web = FastAPI(), FastAPI()

        @daemon.get("/events")
        async def events():
            return StreamingResponse(self._news(), media_type="text/event-stream")

        @daemon.get("/status")
        async def status():
            return {"version": "9"}

        # As the web interface has one, which changes how a stream is stopped
        @web.middleware("http")
        async def headers(request: Request, call_next):
            return await call_next(request)

        @web.get("/live/events")
        async def live(request: Request):
            stream = pages._relay(self.line, request, lambda: True, self.told)
            return StreamingResponse(stream, media_type="text/event-stream")

        for app, name in ((daemon, "daemon.sock"), (web, "web.sock")):
            server = uvicorn.Server(uvicorn.Config(app, uds=str(self.folder / name), log_config=None))
            self._running.append((server, asyncio.create_task(server.serve())))
        await _until(lambda: all(server.started for server, _ in self._running))
        return self

    async def __aexit__(self, *_):
        for server, _ in self._running:
            server.should_exit = server.force_exit = True
        # Connections that weren't given back would keep these waiting, and the test from saying so
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(3):
                await asyncio.gather(*(task for _, task in self._running), return_exceptions=True)
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(3):
                await self.line.close()

    async def browser(self):
        """One that has opened a page and got the first of its news. Returns what closes it."""
        reader, writer = await asyncio.open_unix_connection(str(self.folder / "web.sock"))
        writer.write(b"GET /live/events HTTP/1.1\r\nHost: mycodo\r\n\r\n")
        async with asyncio.timeout(10):
            await reader.readuntil(b"event: status")
        return writer.close


async def _until(what) -> None:
    async with asyncio.timeout(10):
        while not what():
            await asyncio.sleep(0.01)


def test_a_page_thats_left_gives_its_connection_back(tmp_path):
    async def visits():
        async with Servers(tmp_path) as servers:
            for _ in range(3):
                leaving = await asyncio.gather(*(servers.browser() for _ in range(5)))
                assert servers.open == 5
                for leave in leaving:
                    leave()
                await _until(lambda: servers.open == 0)
            assert not pages._READERS

    asyncio.run(visits())


def test_many_open_pages_dont_keep_the_daemon_from_being_asked(tmp_path):
    async def visits():
        async with Servers(tmp_path) as servers:
            # More than the connections a client has when nothing is said about it
            leaving = await asyncio.gather(*(servers.browser() for _ in range(110)))
            assert servers.open == 110
            assert await servers.line.status() == {"version": "9"}
            for leave in leaving:
                leave()
            await _until(lambda: servers.open == 0)

    asyncio.run(visits())
