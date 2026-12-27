"""The service that has a process for each module, started without other users."""

import json
import os
import socket
import subprocess
import sys

import pytest

from tests.isolation.clients import Service, shared


@pytest.fixture
def begin(tmp_path):
    """Starts the service. With the user IDs that are taken already, and the program that installs libraries."""
    started = []

    def begin(*taken, first=70000, uv=None, folder=None, **watch):
        """
        :param folder: what the service is told its folder is, when that's another way to ``tmp_path``
        """
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        words = [sys.executable, "-m", "tests.isolation.hosting", str(theirs.fileno()), str(folder or tmp_path)]
        everyone = shared(tmp_path)
        everyone.mkdir(exist_ok=True)
        environment = {
            **os.environ,
            "MYCODO_FIRST_ID": str(first),
            "MYCODO_TEST_WATCH": json.dumps(watch),
            "MYCODO_TEST_SHARED": str(everyone),
            "MYCODO_TEST_UV": str(uv or ""),
        }
        process = subprocess.Popen([*words, *map(str, taken)], pass_fds=[theirs.fileno()], env=environment)
        theirs.close()
        service = Service(ours)
        service.process = process
        started.append(service)
        return service

    yield begin
    for service in started:
        service.connection.close()
        try:
            service.process.wait(10)
        finally:
            service.process.kill()


@pytest.fixture
def service(begin):
    return begin()
