"""The program in a module's own process, with the daemon's side played by the test."""

import os
import signal
import socket
import subprocess
import sys
import textwrap
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mycodo.isolation import libraries, wire
from mycodo.module import Answer, Change, ModuleError, Reading
from tests.isolation.clients import finished, to_use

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

    def __init__(self, environment=None):
        self.ours, theirs = socket.socketpair()
        self.ours.settimeout(20)
        # And another that it's not to keep, as a copy of the service would have
        other, _ = self.others = socket.socketpair()
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "mycodo.isolation.guest",
                str(theirs.fileno()),
                *([environment] if environment else []),
            ],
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

    def load(self, code, device=None, **options):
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
        said = self.do("load", text=text, path="/custom/tried.py")
        if isinstance(said, list):
            return said
        self.declared = said["declaration"]
        use = to_use(self.declared, device or given)
        return use if isinstance(use, list) else self.do("use", **use)

    def loaded(self, *given, **options):
        said = self.load(*given, **options)
        assert isinstance(said, dict), said
        return said

    def check(self, **options):
        return self.do("check", options=finished(self.declared["options"], options))

    def command(self, method, **fields):
        declared = next(one for one in self.declared["commands"] if one["id"] == method)["fields"]
        return self.call(method, fields=dict(finished(declared, fields)))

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
    said = process.loaded(
        """
        class Tried(Input):
            async def measure(self): return {0: 1.0}
            def calibrate(self, at): pass
            @classmethod
            def validate(cls, options): pass
        """
    )
    assert process.declared["id"] == "tried"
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
    problems = process.load(code)
    assert isinstance(problems, list) and len(problems) >= 1 and message in problems[0][1]


def test_a_module_does_all_it_can_through_the_daemon(process):
    process.answers = {
        "reading": Reading(20.5, NOW, 2.0),
        "history": [[NOW, 1.0], [NOW, 2.0]],
        "outputs.set": Answer("waiting", "It rests"),
        "outputs.state": "on",
    }
    process.loaded(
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
    assert process.asked[1] == ("outputs.set", "c1", "on", None, 5, False, None)
    assert process.asked[3] == ("state.save", "count", "5") and process.asked[4] == ("store", {0: 3.0}, None, False)
    assert process.asked[6] == ("reading", SOURCE, 60)
    assert process.lines() == ["It rests, False, on", "printed Air"]


def test_what_goes_wrong_in_the_daemon_is_the_modules_to_handle(process):
    process.answers = {"outputs.set": ModuleError("There's no such channel"), "store": ValueError("no")}
    process.loaded(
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
    process.loaded(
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
    process.loaded(
        """
        class Tried(Input):
            def measure(self): return {}
            def calibrate(self, at): return at + 0.5
        """
    )
    assert process.command("calibrate", at=3) == "3.5"


def test_its_check_of_the_options_needs_no_device(process):
    process.loaded(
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
    assert process.check(offset=1) is None
    with pytest.raises(ModuleError, match="below 0"):
        process.check(offset=-1)
    assert process.do("check", options={"old": 2}, version=1) == {"offset": 2, "version": 1}


def test_stopping_ends_a_sleep(process):
    process.loaded(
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
    process.loaded(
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
    assert "await asyncio.sleep" in process.command("calibrate", at=1)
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
            self.show("running", step=2)
            self.run_again(5)
    """
    process.loaded(code)
    first, bad, last = (Change("channel", "c1", value, NOW) for value in ("on", "bad", "off"))
    process.call("run", changes=[first])
    assert [asked[0] for asked in process.asked] == ["run_state.save", "show", "run_again"]
    assert process.asked[1][1:] == ("running", {"step": 2})
    process.told.clear()
    with pytest.raises(wire.ModuleFault, match="bad"):
        process.call("run", changes=[first, bad, last])
    assert [told[0] for told in process.told].count("took_change") == 2


def test_the_bus_is_the_daemons(process):
    process.answers = {"bus.i2c": [7, 1, 0x40], "i2c.transfer": [b"\x01\x02", 1], "bus.output_pin": [8, "GPIO17"]}
    process.loaded(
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


def test_a_serial_port_is_the_daemons(process):
    process.answers = {"bus.uart": [3, "/dev/serial0", 9600], "uart": b"12\r"}
    process.loaded(
        """
        class Tried(Input):
            def measure(self):
                port = self.bus.uart()
                port.clear()
                port.write(b"R")
                return {0: float(port.read_until(b"\\r", 2)), 1: port.baud + len(port.read(5))}
        """
    )
    assert process.call("measure") == {0: 12, 1: 9603}
    assert process.asked == [
        ("bus.uart", None),
        ("uart", 3, "clear"),
        ("uart", 3, "write", b"R"),
        ("uart", 3, "read_until", b"\r", 2),
        ("uart", 3, "read", 5, 1.0),
    ]


def test_what_ends_its_own_thread_is_in_the_log(process):
    process.loaded(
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
    process.loaded(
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
    process.loaded(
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
    assert process.command("calibrate", at=1) == "still there"


def test_it_ends_when_the_connection_does_whatever_the_module_does(process):
    process.loaded(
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


def test_options_arrive_checked_and_ready_to_use(process):
    code = """
    import copy
    from mycodo.module import Input

    MODULE = {
        "kind": "input", "id": "tried", "name": "Tried",
        "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}],
        "options": [
            {"id": "i2c", "type": "i2c"},
            {"id": "at", "type": "time_of_day", "label": "At"},
            {"id": "day", "type": "date", "label": "Day"},
            {"id": "keys", "type": "integer", "label": "Keys", "default": 2},
            {"id": "steps", "type": "group_list", "label": "Steps", "options": [
                {"id": "wait", "type": "duration", "label": "Wait"}]},
        ],
    }

    class Tried(Input):
        def measure(self):
            o = self.options
            try:
                o.keys = 3
            except AttributeError as error:
                self.log.info("%s", error)
            self.log.info("%s %s %s", o.i2c.address, o.at.hour + o.day.day, sum(step.wait for step in o.steps))
            self.log.info("%s %s", copy.deepcopy(o) == o, o.i2c)
            return {0: o.keys}
    """
    steps = [{"wait": 1.5}, {"wait": 2}]
    options = {"i2c": {"address": "0x40"}, "at": "06:30", "day": "2026-12-25", "steps": steps}
    process.loaded(code, **options)
    assert process.call("measure") == {0: 2}
    refused, values, same = process.lines()
    assert "keys can't be changed here" in refused and values == "0x40 31 3.5"
    assert same == "True bus=1 address='0x40' path=None"
    process.do("options", options=finished(process.declared["options"], {**options, "keys": 5}))
    assert process.call("measure") == {0: 5}


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    ("code", "said"),
    [
        ("raise Odd()", "Odd: What it says can't be shown"),
        ("raise Odd() from Odd()", "Odd: What it says can't be shown"),
        ("return Shown()", "RuntimeError: not shown"),
        ("return Number()", "KeyboardInterrupt"),
        ("return {0: [Shown()]}", "RuntimeError: not shown"),
    ],
)
def test_a_value_or_an_error_that_fails_itself_is_answered(process, code, said, asynchronous):
    process.loaded(
        f"""
        class Odd(Exception):
            def __str__(self): raise SystemExit(1)
        class Shown:
            def __repr__(self): raise RuntimeError("not shown")
        class Number:
            def __float__(self): raise KeyboardInterrupt()
        class Tried(Input):
            {"async " * asynchronous}def measure(self): {code}
            def calibrate(self, at): return "still here"
        """
    )
    with pytest.raises(wire.ModuleFault, match=said):
        process.call("measure")
    assert process.command("calibrate", at=1) == "still here"


def test_an_interrupt_isnt_for_it_but_for_what_it_starts(process):
    process.loaded(
        """
        import signal, subprocess
        class Tried(Input):
            def measure(self):
                started = subprocess.Popen(["sleep", "30"])
                started.send_signal(signal.SIGINT)
                return {0: started.wait(10)}
        """
    )
    process.process.send_signal(signal.SIGINT)
    assert process.call("measure") == {0: -signal.SIGINT}


def environment(tmp_path):
    """A folder as uv builds one, with no library in it."""
    venv = tmp_path / "environment"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/python").symlink_to(libraries.base_python())
    (venv / "pyvenv.cfg").write_text(f"home = {Path(libraries.base_python()).parent}\n")
    libraries.site_packages(venv).mkdir(parents=True)
    return venv


@pytest.fixture
def with_libraries(tmp_path):
    """A module's process that's started with an environment, which a test fills first."""
    started = []

    def start():
        started.append(Process(str(tmp_path / "environment")))
        return started[0]

    yield start
    for one in started:
        one.close()


def test_it_has_its_own_libraries_and_none_of_mycodos(process, with_libraries, tmp_path):
    needs = "import pydantic\nclass Tried(Input):\n    def measure(self): return {0: pydantic.MINE}"
    ((_, message),) = process.load(needs)
    assert "imports pydantic at the top, which isn't installed" in message
    # Another version than Mycodo's, also by a .pth file, which some libraries have. What such a file runs is
    # the module's code, and what it prints is in the module's log.
    (tmp_path / "elsewhere/pydantic").mkdir(parents=True)
    (tmp_path / "elsewhere/pydantic/__init__.py").write_text("MINE = 7")
    packages = libraries.site_packages(environment(tmp_path))
    (packages / "more.pth").write_text(f"{tmp_path / 'elsewhere'}\nimport sys; print('found by a .pth file')\n")
    process = with_libraries()
    process.loaded(needs)
    assert process.call("measure") == {0: 7}
    assert "found by a .pth file" in process.lines()


def test_what_modules_import_is_tried_in_a_process_that_has_the_libraries(with_libraries, tmp_path):
    packages = libraries.site_packages(environment(tmp_path))
    (packages / "works.py").write_text("print('imported')")
    (packages / "inside").mkdir()
    (packages / "inside/__init__.py").write_text("")
    (packages / "inside/part.py").write_text("")
    (packages / "fails.py").write_text("raise RuntimeError('A part of it is not there')")
    (packages / "leaves.py").write_text("import sys; sys.exit(3)")
    process = with_libraries()
    assert process.do("try", imports=["works", "inside.part", "json"]) == {"imported": 3}
    assert process.do("try", imports=[]) == {"imported": 0}
    for names, why in (
        (["works", "fails"], "import fails: RuntimeError: A part of it is not there"),
        (["isnt_there"], "import isnt_there: ModuleNotFoundError"),
        (["leaves"], "import leaves: SystemExit: 3"),
        (["os; import sys"], "isn't the name of something to import"),
        ([7], "isn't the name of something to import"),
    ):
        with pytest.raises(ModuleError, match=why):
            process.do("try", imports=names)
    assert "imported" in process.lines()


def test_one_that_cant_be_used_says_so_when_its_tried(tmp_path):
    process = Process(str(tmp_path / "not-there"))
    try:
        with pytest.raises(ModuleError, match="aren't for Python"):
            process.do("try", imports=["json"])
    finally:
        process.close()


STARTS_PYTHON = """
    import os, subprocess, sys
    class Tried(Input):
        def measure(self):
            asks = "import sys; print(sys.prefix); import mine; print(mine.MINE); import pydantic"
            done = subprocess.run([sys.executable, "-c", asks], capture_output=True, text=True)
            print(sys.executable)
            print(done.stdout + done.stderr)
            print(os.environ.get("VIRTUAL_ENV"), os.environ["PATH"].split(os.pathsep)[0])
            print(os.environ["PATH"])
            return {0: 1.0}
"""
MYCODOS = os.path.join(sys.prefix, "bin")


@pytest.fixture
def from_mycodos_environment(monkeypatch):
    """Mycodo started by hand from its activated environment, as `uv run` does too: a module's process is
    told of that environment unless it's taken out."""
    monkeypatch.setenv("VIRTUAL_ENV", sys.prefix)
    monkeypatch.setenv("PATH", f"{MYCODOS}{os.pathsep}{os.environ.get('PATH', os.defpath)}")


def test_a_python_it_starts_itself_has_its_libraries_and_not_mycodos(
    from_mycodos_environment, with_libraries, tmp_path
):
    venv = environment(tmp_path)
    (libraries.site_packages(venv) / "mine.py").write_text("MINE = 7")
    process = with_libraries()
    process.loaded(STARTS_PYTHON)
    process.call("measure")
    its_python, *said, has, path = process.lines()
    assert its_python == str(venv / "bin/python")
    assert said[:2] == [str(venv), "7"]
    assert "No module named 'pydantic'" in said[-1]
    assert has == f"{venv} {venv / 'bin'}"
    assert MYCODOS not in path.split(os.pathsep)


def test_without_libraries_of_its_own_the_python_it_starts_isnt_mycodos_either(from_mycodos_environment, process):
    process.loaded(STARTS_PYTHON)
    process.call("measure")
    its_python, *said, has, path = process.lines()
    assert its_python == libraries.base_python() != sys.executable
    assert "No module named 'mine'" in said[-1]
    assert has.startswith("None ")
    assert MYCODOS not in path.split(os.pathsep)


def test_libraries_for_another_python_arent_used(with_libraries, tmp_path):
    venv = environment(tmp_path)
    libraries.site_packages(venv).rename(venv / "lib/python2.7")
    process = with_libraries()
    ((where, message),) = process.load("class Tried(Input):\n    def measure(self): return {0: 1.0}")
    assert where == "libraries"
    assert f"aren't for Python {libraries.python_version()}" in message
