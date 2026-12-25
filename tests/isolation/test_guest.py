"""The program in a module's own process, with the daemon's side played by the test."""

import socket
import subprocess
import sys
import textwrap
import time
from datetime import UTC, datetime

import pytest

from mycodo.isolation import wire
from mycodo.module import Answer, Change, ModuleError, Reading
from mycodo.units import Units

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="A module's process is given its connection by Linux")

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
INPUT = """
from mycodo.module import Input, ModuleError, SetupError

MODULE = {
    "kind": "input",
    "id": "tried",
    "name": "Tried",
    "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}],
    "options": [
        {"id": "offset", "type": "number", "label": "Offset", "default": 1.0},
        {"id": "from", "type": "measurement", "label": "From"},
    ],
}

"""

SOURCE = "0b2f7a4e-5c1d-4e8a-9f3b-2d6c8e1a7b90"
COMMAND = """
MODULE["commands"] = [
    {"id": "calibrate", "label": "Calibrate", "fields": [{"id": "at", "type": "number", "label": "At"}]}
]
"""


class Process:
    """A module's process, and what it asked for and said."""

    def __init__(self):
        self.ours, theirs = socket.socketpair()
        self.ours.settimeout(20)
        # And another that it's not to keep, as a copy of the service would have
        other, _ = self.others = socket.socketpair()
        self.process = subprocess.Popen(
            [sys.executable, "-m", "mycodo.isolation.guest", str(theirs.fileno())],
            pass_fds=[theirs.fileno(), other.fileno()],
        )
        theirs.close()
        self.reading = self.ours.makefile("rb")
        self.asked, self.told, self.answers, self.number = [], [], {}, 0

    def send(self, **message):
        self.ours.sendall(wire.pack(message))

    def read(self):
        header = self.reading.read(wire.HEADER.size)
        return wire.unpack(self.reading.read(wire.length(header)))

    def begin(self, do, **given):
        self.number += 1
        self.send(do=do, id=self.number, **given)
        return self.number

    def until_done(self, number):
        """Answer what it asks until a call is done, and return the message that says so."""
        while True:
            message = self.read()
            if "ask" in message:
                self.asked.append((message["what"], *message["given"]))
                answer = self.answers.get(message["what"])
                if isinstance(answer, Exception):
                    self.send(answer=message["ask"], error=wire.error_out(answer))
                else:
                    self.send(answer=message["ask"], value=answer)
            elif "tell" in message:
                self.told.append((message["tell"], *message["given"]))
            elif message["done"] == number:
                return message

    def do(self, do, **given):
        done = self.until_done(self.begin(do, **given))
        if "problems" in done:
            return done["problems"]
        if "error" in done:
            raise wire.error_of_a_module(done["error"])
        return done["value"]

    def load(self, code, device=None, refused=False, **options):
        given = {
            "log_level": "info",
            "options": options,
            "channels": [],
            "measurements": [{"id": "m0", "channel": 0, "name": "Air", "kind": "temperature"}],
            "state": {"count": 4},
            "run_state": {},
        }
        text = textwrap.dedent(code) if "MODULE = {" in code else INPUT + textwrap.dedent(code)
        if "def calibrate" in code:
            text += COMMAND
        said = self.do("load", text=text, path="/custom/tried.py", units=Units().own(), device=device or given)
        assert refused or isinstance(said, dict), said
        return said

    def call(self, method, *given, **more):
        return self.do("call", method=method, given=given, **more)

    def lines(self):
        return [told[2] for told in self.told if told[0] == "log"]

    def close(self):
        for one in (self.ours, *self.others):
            one.close()
        self.reading.close()
        try:
            return self.process.wait(10)
        finally:
            self.process.kill()


@pytest.fixture
def process():
    started = Process()
    yield started
    started.close()


def test_it_says_what_a_module_declares_and_has(process):
    said = process.load(
        """
        class Tried(Input):
            async def measure(self): return {0: 1.0}
            def calibrate(self, at): pass
            @classmethod
            def validate(cls, options): pass
        """
    )
    assert said["declaration"]["id"] == "tried"
    assert said["methods"] == {"measure": True, "calibrate": False, "validate": False}


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("class Tried(Input:\n    pass", "Line "),
        ("import a_library_that_isnt_there", "isn't installed"),
        ("import sys\nsys.exit(3)", "SystemExit: 3"),
        ("1 / 0", "ZeroDivisionError"),
        ("class Tried(Input): pass", "needs a measure() method"),
        ("class Tried(Input):\n    def measure(self): pass\nMODULE['links'] = {'a': {1}}", "isn't plain data"),
    ],
)
def test_what_is_wrong_with_a_file_is_said(process, code, message):
    problems = process.load(code, refused=True)
    assert isinstance(problems, list) and len(problems) >= 1 and message in problems[0][1]


def test_a_module_does_all_it_can_through_the_daemon(process):
    process.answers = {
        "reading": Reading(20.5, NOW, 2.0),
        "history": [[NOW, 1.0], [NOW, 2.0]],
        "outputs.set": Answer("waiting", "It rests"),
        "outputs.state": "on",
    }
    process.load(
        """
        from datetime import UTC, datetime, timedelta

        class Tried(Input):
            def measure(self):
                since = datetime(2026, 12, 25, tzinfo=UTC)
                source = self.options.__getattribute__("from")
                past = [value for _, value in self.history(source, since, every=timedelta(minutes=1))]
                answer = self.outputs.set("c1", "on", duration=5)
                self.log.info("%s, %s, %s", answer.why, answer.done, self.outputs.state("c1"))
                self.state["count"] = self.state["count"] + 1
                self.store({0: 3.0})
                self.problem("Dirty")
                name = self.measurements[0].name
                print("printed", name)
                fahrenheit = self.units.convert(100, "celsius", "fahrenheit")
                return {0: self.latest(source, 60) + self.options.offset, 1: sum(past), 2: fahrenheit}
        """,
        **{"from": {"measurement": SOURCE}},
    )
    assert process.call("measure") == {0: 21.5, 1: 3.0, 2: pytest.approx(212.0)}
    assert [asked[0] for asked in process.asked] == [
        "history", "outputs.set", "outputs.state", "state.save", "store", "problem", "reading",
    ]  # fmt: skip
    assert process.asked[1] == ("outputs.set", "c1", "on", None, 5)
    assert process.asked[3] == ("state.save", "count", "5") and process.asked[4] == ("store", {0: 3.0}, None)
    assert process.asked[6] == ("reading", SOURCE, 60)
    assert process.lines() == ["It rests, False, on", "printed Air"]


def test_what_goes_wrong_in_the_daemon_is_the_modules_to_handle(process):
    process.answers = {"outputs.set": ModuleError("There's no such channel"), "store": ValueError("no")}
    process.load(
        """
        class Tried(Input):
            def measure(self):
                try:
                    self.outputs.set("gone", "on")
                except ModuleError as error:
                    self.log.warning("%s", error)
                self.store({0: 1})
        """
    )
    with pytest.raises(wire.ModuleFault, match="ValueError: no"):
        process.call("measure")
    assert process.lines() == ["There's no such channel"]


def test_an_error_has_the_users_own_line_with_it(process):
    process.load(
        """
        class Tried(Input):
            def setup(self):
                raise SetupError("No sensor at 0x40")
            def measure(self):
                return {0: 1 / 0}
        """
    )
    with pytest.raises(ModuleError, match="No sensor at 0x40"):
        process.call("setup")
    with pytest.raises(wire.ModuleFault, match="ZeroDivisionError") as failed:
        process.call("measure")
    assert "return {0: 1 / 0}" in failed.value.trace and "/custom/tried.py" in failed.value.trace


def test_a_command_gets_its_fields_as_they_are_declared(process):
    process.load(
        """
        class Tried(Input):
            def measure(self): return {}
            def calibrate(self, at): return at + 0.5
        """
    )
    assert process.call("calibrate", fields={"at": 3}) == "3.5"


def test_its_check_of_the_options_needs_no_device(process):
    process.load(
        """
        class Tried(Input):
            def measure(self): return {}
            @classmethod
            def validate(cls, options):
                if options.offset < 0:
                    raise ModuleError("The offset can't be below 0")
            @classmethod
            def upgrade_options(cls, version, options):
                return {"offset": options["old"], "version": version}
        """
    )
    assert process.do("check", options={"offset": 1}) is None
    with pytest.raises(ModuleError, match="below 0"):
        process.do("check", options={"offset": -1})
    assert process.do("check", options={"old": 2}, version=1) == {"offset": 2, "version": 1}


def test_stopping_ends_a_sleep(process):
    process.load(
        """
        class Tried(Input):
            def measure(self):
                self.log.info("sleeping")
                self.sleep(60)
                return {0: float(self.stopping)}
        """
    )
    number, began = process.begin("call", method="measure"), time.monotonic()
    assert process.read()["tell"] == "log"
    process.send(do="stop")
    assert process.until_done(number)["value"] == {0: 1.0}
    assert time.monotonic() - began < 10


def test_async_methods_run_beside_each_other_and_can_be_cancelled(process):
    process.load(
        """
        import asyncio

        class Tried(Input):
            async def measure(self):
                self.log.info("%s", self.latest("m1"))
                await asyncio.sleep(60)
            async def calibrate(self, at):
                try:
                    self.sleep(1)
                except ModuleError as error:
                    return error
        """
    )
    number = process.begin("call", method="measure")
    assert "await asyncio.sleep" in process.call("calibrate", fields={"at": 1})
    process.send(do="cancel", id=number)
    assert process.until_done(number)["error"]["name"] == "CancelledError"


def test_a_function_is_told_each_change_and_says_which_it_took(process):
    code = """
    from mycodo.module import Function

    MODULE = {"kind": "function", "id": "tried", "name": "Tried", "on_change": True}

    class Tried(Function):
        def changed(self, change):
            self.log.info("%s %s", change.id, change.value)
            if change.value == "bad":
                raise ValueError(change.value)
        def run(self):
            self.run_state["step"] = 2
            self.show("running")
            self.run_again(5)
    """
    process.load(code)
    first, bad, last = (Change("channel", "c1", value, NOW) for value in ("on", "bad", "off"))
    process.call("run", changes=[first])
    assert [asked[0] for asked in process.asked] == ["run_state.save", "show", "run_again"]
    process.told.clear()
    with pytest.raises(wire.ModuleFault, match="bad"):
        process.call("run", changes=[first, bad, last])
    assert [told[0] for told in process.told].count("took_change") == 2


def test_the_bus_is_the_daemons(process):
    process.answers = {"bus.i2c": [7, 1, 0x40], "i2c.transfer": [b"\x01\x02", 1], "bus.output_pin": [8, "GPIO17"]}
    process.load(
        """
        class Tried(Input):
            def measure(self):
                sensor, pin = self.bus.i2c(), self.bus.output_pin("GPIO17", on=False)
                with sensor.held():
                    read = sensor.read_register(0xF0, 2)
                pin.on()
                return {0: read[1], 1: sensor.address}
        """
    )
    assert process.call("measure") == {0: 2, 1: 0x40}
    assert process.asked == [
        ("bus.i2c", None),
        ("bus.output_pin", "GPIO17", False, False),
        ("i2c.hold", 7),
        ("i2c.transfer", 7, b"\xf0", 2),
        ("i2c.let_go", 7),
        ("pin", 8, "set", True),
    ]


def test_what_ends_its_own_thread_is_in_the_log(process):
    process.load(
        """
        import threading

        class Tried(Input):
            def measure(self):
                thread = threading.Thread(target=lambda: 1 / 0, name="reader")
                thread.start()
                thread.join()
                return {}
        """
    )
    process.call("measure")
    assert process.lines() == ["Its thread reader ended: division by zero"]


def test_a_module_finds_nothing_open_but_its_own_connection(process):
    process.load(
        """
        import os

        class Tried(Input):
            def measure(self):
                # What the listing itself had open is gone by the time it's looked at
                listed = [f"/proc/self/fd/{name}" for name in os.listdir("/proc/self/fd")]
                found = [os.readlink(one) for one in listed if os.path.lexists(one)]
                self.log.info("%s", " ".join(one.split(":")[0] for one in found))
                return {}
        """
    )
    process.call("measure")
    # Its three standard ones, which lead nowhere, and the connection
    assert sorted(process.lines()[0].split()) == ["/dev/null", "/dev/null", "/dev/null", "socket"]


def test_what_is_too_long_to_send_is_an_error_and_not_the_end(process):
    process.load(
        """
        class Tried(Input):
            def measure(self):
                return {0: "x" * 2_000_000}
            def calibrate(self, at):
                return "still there"
        """
    )
    with pytest.raises(ModuleError, match="too long"):
        process.call("measure")
    assert process.call("calibrate", fields={"at": 1}) == "still there"


def test_it_ends_when_the_connection_does_whatever_the_module_does(process):
    process.load(
        """
        class Tried(Input):
            def measure(self):
                self.log.info("busy")
                while True:
                    try:
                        while True: pass
                    except BaseException: pass
        """
    )
    process.begin("call", method="measure")
    assert process.read()["tell"] == "log"
    began = time.monotonic()
    assert process.close() == 0 and time.monotonic() - began < 5
