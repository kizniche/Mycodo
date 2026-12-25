"""The daemon's end of the service for modules, as short as the tests need it."""

import json
import socket

from mycodo.isolation import wire
from mycodo.units import Units

MODULE = """
import os, signal, subprocess, time
from mycodo.module import Input

MODULE = {
    "kind": "input", "id": "tried", "name": "Tried",
    "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}],
    "commands": [{"id": "do", "label": "Do", "fields": [{"id": "code", "type": "text", "label": "Code"}]}],
}

class Tried(Input):
    def measure(self): return {0: 1.0}
    def do(self, code):
        found = {"self": self}
        exec(code, globals(), found)
        return found.get("said")
"""


class Guest:
    """The daemon's end of one copy's connection."""

    def __init__(self, number, uid, connection):
        self.number, self.uid, self.connection = number, uid, connection
        connection.settimeout(20)
        self.reading = connection.makefile("rb")
        self.lines = []

    def load(self):
        device = {"log_level": "info", "options": {}, "channels": [], "measurements": [], "state": {}, "run_state": {}}
        said = self.call({"do": "load", "text": MODULE, "path": "/tried.py", "units": Units().own(), "device": device})
        assert said["declaration"]["id"] == "tried"
        return self

    def send(self, message):
        self.connection.sendall(wire.pack({"id": 1, **message}))

    def call(self, message):
        self.send(message)
        while True:
            header = self.reading.read(wire.HEADER.size)
            if not header:
                raise EOFError
            message = wire.unpack(self.reading.read(wire.length(header)))
            if "done" in message:
                assert "error" not in message, message
                return message["value"]
            self.lines.append(message["given"][1])

    def do(self, code):
        """Run a line in the copy. What it puts into ``said`` comes back."""
        return self.call(self.doing(code))

    @staticmethod
    def doing(code):
        return {"do": "call", "method": "do", "fields": {"code": code}}

    def is_gone(self):
        return self.reading.read(1) == b""


class Service:
    """The service, and the daemon's end of its connection."""

    def __init__(self, connection):
        self.connection = connection
        connection.settimeout(20)
        self.number, self.answers, self.ended = 0, {}, {}

    def order(self, do, **given):
        self.number += 1
        self.connection.send(json.dumps({"id": self.number, "do": do, **given}).encode())
        return self.number

    def answer(self, number):
        while number not in self.answers:
            self.read()
        return self.answers.pop(number)

    def read(self):
        said, handed, _, _ = socket.recv_fds(self.connection, 65536, 1)
        assert said, "The service is gone"
        message = json.loads(said)
        if "ended" in message:
            self.ended[message["ended"]] = message["why"]
            return
        number = message["id"]
        if "copy" in message:
            message = Guest(message["copy"], message["uid"], socket.socket(fileno=handed[0]))
        self.answers[number] = message

    def do(self, do, **given):
        answer = self.answer(self.order(do, **given))
        if isinstance(answer, dict) and "refused" in answer:
            raise RuntimeError(answer["refused"])
        return answer

    def start(self, key=None, **limits):
        return self.do("start", key=key, limits=limits).load()

    def why(self, guest):
        while guest.number not in self.ended:
            self.read()
        return self.ended[guest.number]
