"""Shared by the tests."""

import asyncio


async def eventually(check, timeout=10.0):
    """Wait until ``check()`` is true: the daemon works on its own time, and a Raspberry Pi can be slow."""
    deadline = asyncio.get_running_loop().time() + timeout
    while not check() and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.01)
    assert check()
