"""The service for modules, as a process without any rights: for the tests that need no other user."""

import contextlib
import dataclasses
import os
import signal
import socket
import sys
from pathlib import Path

from mycodo.isolation import guest
from mycodo.isolation.fence import Fence, set_limits
from mycodo.isolation.host import FIRST_ID, Host


class Unfenced(Fence):
    """Every copy is the same user, and is ended by its session. Only here: the service has no such way."""

    def __init__(self, taken: set[int]) -> None:
        self.pids: dict[str, int] = {}
        self.taken = taken

    def prepare(self):
        pass

    def is_free(self, uid):
        return uid not in self.taken

    def make_folder(self, folder, uid):
        folder.mkdir(mode=0o700)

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

    def become(self, uid, limits):
        # All of them, and the test, are one user here, whose processes the kernel counts together
        set_limits(dataclasses.replace(limits, processes=100_000))


if __name__ == "__main__":
    orders = socket.socket(fileno=int(sys.argv[1]))
    taken = {int(one) for one in sys.argv[3:]}
    first = int(os.environ.get("MYCODO_FIRST_ID", FIRST_ID))
    Host(orders, Path(sys.argv[2]), Unfenced(taken), guest.run, first).serve()
