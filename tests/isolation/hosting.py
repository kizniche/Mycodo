"""The service for modules, as a process without any rights: for the tests that need no other user."""

import contextlib
import dataclasses
import json
import os
import signal
import socket
import sys
from pathlib import Path

from mycodo.isolation import guest
from mycodo.isolation.fence import Fence, FenceError, Room, set_limits
from mycodo.isolation.host import FIRST_ID, Host, Watch

# The room a disk has here before anything is written
ROOM = 10**12


def held(folder):
    """Bytes of the files in a folder, however deep."""
    total = 0
    for inside, _, files in os.walk(folder):
        for name in files:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(inside, name)).st_blocks * 512
    return total


class Unfenced(Fence):
    """Every copy is the same user, and is ended by its session. Only here: the service has no such way."""

    def __init__(self, taken: set[int], state: Path) -> None:
        self.pids: dict[str, int] = {}
        self.taken = taken
        self.state = state

    def prepare(self):
        pass

    def is_free(self, uid):
        return uid not in self.taken

    def make_folder(self, folder, uid):
        folder.mkdir(mode=0o700)

    def used(self, places):
        # With what a test says others have there: here every copy is the same user, and counts the same files
        others = self.state / "others-have"
        return sum(held(place) for place in places) + (int(others.read_text()) if others.exists() else 0)

    def free(self, folder):
        # A disk of its own, which only the devices write to, and what a test says is written unseen
        unseen = self.state / "written-unseen"
        return Room(ROOM - held(folder) - (int(unseen.read_text() or 0) if unseen.exists() else 0), ROOM)

    def members(self, name):
        return (self.pids[name],)

    def enclose(self, name, pid, limits):
        self.pids[name] = pid

    def end(self, name):
        with contextlib.suppress(ProcessLookupError):
            os.kill(self.pids[name], signal.SIGKILL)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self.pids[name], signal.SIGKILL)

    def is_empty(self, name):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self.pids[name], 0)
            return False
        return True

    def become(self, uid, limits, looked_at=False):
        if (self.state / "no-copies").exists():
            # A test's way to have no count come back
            raise FenceError("No copy can be made now")
        # All of them, and the test, are one user here, whose processes the kernel counts together
        set_limits(dataclasses.replace(limits, processes=100_000))


if __name__ == "__main__":
    orders = socket.socket(fileno=int(sys.argv[1]))
    taken = {int(one) for one in sys.argv[3:]}
    first = int(os.environ.get("MYCODO_FIRST_ID", FIRST_ID))
    state = Path(sys.argv[2])
    # How it looks at what's written, when a test wants it other than usual, and the folder that stands in for
    # the ones everyone can write in: never the system's own
    watch = Watch(**json.loads(os.environ.get("MYCODO_TEST_WATCH", "{}")))
    shared = tuple(Path(one) for one in os.environ.get("MYCODO_TEST_SHARED", "").split(":") if one)
    uv = Path(os.environ["MYCODO_TEST_UV"]) if os.environ.get("MYCODO_TEST_UV") else None
    Host(orders, state, Unfenced(taken, state), guest.run, first, watch, shared, uv).serve()
