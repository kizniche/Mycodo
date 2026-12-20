"""A browser for the web interface's tests: it talks to the app directly, with no server in between."""

import asyncio

import httpx


class Browser:
    """Requests to the app, with cookies kept from one to the next as a browser keeps them.

    Redirects aren't followed, so a test sees where each one leads.
    """

    def __init__(self, app) -> None:
        self._loop = asyncio.new_event_loop()
        self._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://mycodo.test", follow_redirects=False
        )
        self.cookies = self._client.cookies

    def get(self, url, **more):
        return self._loop.run_until_complete(self._client.get(url, **more))

    def post(self, url, **more):
        return self._loop.run_until_complete(self._client.post(url, **more))

    def request(self, method, url, **more):
        return self._loop.run_until_complete(self._client.request(method, url, **more))

    def close(self) -> None:
        self._loop.run_until_complete(self._client.aclose())
        self._loop.close()
