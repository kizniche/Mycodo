"""The daemon's end of the service for modules, as short as the tests need it."""

import json
import socket
import sys
from pathlib import Path

from mycodo.isolation import wire
from mycodo.registry import check_declaration
from mycodo.registry import options as tools
from mycodo.units import Units


def finished(declared, values):
    """What the daemon does with values before a module's process gets them: check them against the options."""
    return tools.finished(tools.validate(tools.build_model("tried", declared), values))


def to_use(declaration, device=None):
    """What's sent after a module was loaded. A list of problems when what it declares isn't right."""
    problems = check_declaration(declaration, Units())
    if problems:
        return [[problem.field, problem.message] for problem in problems]
    if device is not None:
        inside = declaration.get("channel_options", [])
        channels = [{**one, "options": finished(inside, one["options"])} for one in device["channels"]]
        options = finished(declaration.get("options", []), device["options"])
        device = {**device, "options": options, "channels": channels}
    return {"units": Units().own(), "device": device}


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
        said = self.call({"do": "load", "text": MODULE, "path": "/tried.py"})
        assert self.call({"do": "use", **to_use(said["declaration"], device)})["methods"]["measure"] is False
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

    def ask(self, **message):
        """One thing asked of a copy that installs libraries, and its answer."""
        self.connection.sendall(wire.pack(message))
        header = self.reading.read(wire.HEADER.size)
        if not header:
            raise EOFError
        return wire.unpack(self.reading.read(wire.length(header)))

    def do(self, code):
        """Run a line in the copy. What it puts into ``said`` comes back."""
        return self.call(self.doing(code))

    @staticmethod
    def doing(code):
        return {"do": "call", "method": "do", "fields": {"code": code}}

    def is_gone(self):
        try:
            return self.reading.read(1) == b""
        except ConnectionResetError:
            # It ended before it had read all it was sent
            return True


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

    def refused(self, number):
        return self.answer(number)["refused"]

    def start(self, key=None, environment=None, **limits):
        with_libraries = {} if environment is None else {"environment": environment}
        return self.do("start", key=key, limits=limits, **with_libraries).load()

    def why(self, guest):
        while guest.number not in self.ended:
            self.read()
        return self.ended[guest.number]


def standin(folder):
    """The stand-in for uv, as a program in a folder."""
    from tests.isolation import standin_uv  # noqa: PLC0415

    program = folder / "uv"
    program.write_text(f"#!{sys.executable}\n" + Path(standin_uv.__file__).read_text())
    program.chmod(0o755)
    return program


def shared(tmp_path):
    """The folder that stands in for the ones every module can write in."""
    return tmp_path.with_name(tmp_path.name + "-everyone")
