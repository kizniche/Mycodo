"""Anonymous statistics: what's sent, under which ID, and when. Nothing in here reaches a server."""

import asyncio
import hashlib
import sys
import threading
from datetime import UTC, datetime, timedelta

import pytest

from mycodo import __version__
from mycodo.admin.system import INFO
from mycodo.services import statistics
from mycodo.services.settings import SettingsService
from mycodo.services.statistics import Statistics, Told, hardware_id, lines, report
from mycodo.web import statistics as pages

NOW = datetime(2027, 1, 5, 12, tzinfo=UTC)
CPU = "processor\t: 0\nRevision\t: d04170\nSerial\t\t: 10000000abcdef01\nModel\t\t: Raspberry Pi 5\n"


def computer(root, cpu=CPU, version='"12"', cards=None):
    """The files of a system that are looked at."""
    for name, text in {"proc/cpuinfo": cpu, "etc/os-release": f"ID=debian\nVERSION_ID={version}\n"}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8", newline="\n")
    for name, (address, assigned, built_in) in (cards or {}).items():
        card = root / "sys/class/net" / name
        card.mkdir(parents=True)
        (card / "address").write_text(f"{address}\n", encoding="ascii", newline="\n")
        (card / "addr_assign_type").write_text(f"{assigned}\n", encoding="ascii")
        if built_in:
            (card / "device").mkdir()
    return root


def of_mycodo_8(serial, address):
    return hashlib.sha256(f"{serial}_{address}".encode()).hexdigest()[:10]


def test_the_id_is_the_one_mycodo_8_has_for_the_computer(tmp_path):
    root = computer(tmp_path, cards={"eth0": ("d8:3a:dd:00:00:01", 0, True), "wlan0": ("d8:3a:dd:00:00:02", 0, True)})
    assert hardware_id(root) == of_mycodo_8("10000000abcdef01", "d8:3a:dd:00:00:01\n")


def test_a_pi_without_a_network_socket_has_the_one_of_mycodo_8_too(tmp_path):
    assert hardware_id(computer(tmp_path)) == of_mycodo_8("10000000abcdef01", "ER")


@pytest.mark.parametrize("serial", ["1a2b3c4d", "0"])
def test_a_board_with_a_short_serial_number_has_the_one_of_mycodo_8_too(tmp_path, serial):
    root = computer(tmp_path, cpu=f"Serial\t\t: {serial}\nModel\t\t: a board\n", cards={"eth0": ("02:01", 3, True)})
    # Mycodo 8 takes a piece of a certain length out of the line, and the line's end with it
    assert hardware_id(root) == of_mycodo_8(f"{serial}\n", "02:01\n")


@pytest.mark.skipif(sys.platform == "win32", reason="made of links")
def test_a_card_in_a_usb_socket_is_the_last_one_to_go_by(tmp_path):
    cards = {"enx00e04c000001": ("00:e0:4c:00:00:01", 0, False), "wlp4s0": ("a8:a1:59:00:00:02", 0, True)}
    root = computer(tmp_path, cpu="processor\t: 0\n", cards=cards)
    stick = root / "sys/devices/pci0000:00/usb1/1-2"
    stick.mkdir(parents=True)
    (root / "sys/class/net/enx00e04c000001/device").symlink_to(stick)
    assert hardware_id(root) == of_mycodo_8("0", "a8:a1:59:00:00:02\n")


def test_a_pc_goes_by_a_card_that_is_built_in(tmp_path):
    cards = {
        "br-0a1b": ("02:42:00:00:00:01", 3, False),
        "enp2s0": ("02:00:00:00:00:09", 3, True),
        "enp3s0": ("a8:a1:59:00:00:01", 0, True),
        "wlp4s0": ("a8:a1:59:00:00:02", 0, True),
    }
    root = computer(tmp_path, cpu="processor\t: 0\nmodel name\t: a PC\n", cards=cards)
    assert hardware_id(root) == of_mycodo_8("0", "a8:a1:59:00:00:01\n")


def test_a_computer_without_either_has_none(tmp_path):
    cards = {"docker0": ("02:42:00:00:00:01", 3, False)}
    assert hardware_id(computer(tmp_path, cpu="processor\t: 0\n", cards=cards)) == ""
    assert hardware_id(tmp_path / "nothing") == ""


@pytest.mark.parametrize(
    ("version", "sent"), [('"12"', "12.0"), ("13", "13.0"), ('"24.04"', "24.04"), ('"rolling"', "0.0")]
)
def test_what_is_sent_is_very_little(tmp_path, version, sent):
    assert report(3, computer(tmp_path, version=version)) == (
        Told("Mycodo_revision", __version__),
        Told("os_version", sent),
        Told("RPi_revision", "d04170"),
        Told("num_relays", "3"),
    )


def test_what_is_not_known_is_sent_as_mycodo_8_sends_it(tmp_path):
    assert {one.name: one.value for one in report(0, tmp_path)}["os_version"] == "0.0"
    assert {one.name: one.value for one in report(0, tmp_path)}["RPi_revision"] == "0000"


def test_it_is_written_as_influxdb_reads_it():
    told = (Told("Mycodo_revision", "9.0.0"), Told("num_relays", 'a "b" \\'))
    assert lines("0123456789", told) == (
        'Mycodo_revision,anonymous_id=0123456789,major=9 value="9.0.0"\n'
        'num_relays,anonymous_id=0123456789,major=9 value="a \\"b\\" \\\\"\n'
    )


class Server:
    def __init__(self):
        self.got, self.down, self.meanwhile = [], False, None

    def __call__(self, text):
        self.got.append(text)
        if self.meanwhile:
            self.meanwhile()
        if self.down:
            raise OSError("no network")


@pytest.fixture
def server():
    return Server()


@pytest.fixture
def make(database, server, tmp_path):
    def made(installed=True, root=None):
        found = root or computer(tmp_path / "computer")
        return Statistics(SettingsService(database), lambda: 2, lambda: installed, server, found)

    return made


def test_they_are_sent_from_the_start_and_not_once_they_are_turned_off(make, server):
    one = make()
    assert one.on and one.send_if_due(NOW) and len(server.got) == 1
    one.turn(False)
    assert not one.send_if_due(NOW + timedelta(days=2)) and not make().send_if_due(NOW + timedelta(days=2))
    assert len(server.got) == 1


def test_a_checkout_sends_nothing(make, server):
    one = make(installed=False)
    assert not one.send_if_due(NOW)
    assert server.got == [] and not one.about()["possible"]


def test_they_are_sent_once_a_day_also_over_a_restart(make, server):
    make().turn(True)
    assert make().send_if_due(NOW)
    assert f"anonymous_id={make().id},major=9 " in server.got[0] and len(server.got[0].splitlines()) == 4
    assert make().about()["sent"] == NOW.isoformat()
    assert not make().send_if_due(NOW + timedelta(hours=23))
    assert make().send_if_due(NOW + timedelta(hours=25))
    # The clock was wrong when they were sent last
    assert make().send_if_due(NOW - timedelta(days=300))


def test_what_was_sent_is_shown_to_the_letter(make, server):
    one = make()
    before = one.collected()
    assert before["sent"] == "" and before["text"].startswith(f"Mycodo_revision,anonymous_id={one.id},major=9 value=")
    assert before["to"] == "127.0.0.1:9"
    one.send_if_due(NOW)
    assert (one.collected()["text"], one.collected()["sent"]) == (server.got[0], NOW.isoformat())
    # Also when it would be another by now
    one._outputs = lambda: 7
    assert one.collected()["text"] == server.got[0]
    one.turn(False)
    assert one.collected()["sent"] == "" and "num_relays," in one.collected()["text"]
    assert 'value="7"' in one.collected()["text"]


def test_an_id_that_isnt_made_up_yet_is_said_so(make, tmp_path):
    assert "anonymous_id=(made up when it's first sent)," in make(root=tmp_path / "bare").collected()["text"]


def test_what_does_not_arrive_is_tried_again_later(make, server):
    one = make()
    one.turn(True)
    server.down = True
    assert not one.send_if_due(NOW) and one.about()["sent"] == ""
    assert not one.send_if_due(NOW + timedelta(hours=5)) and len(server.got) == 1
    server.down = False
    assert one.send_if_due(NOW + timedelta(hours=7)) and len(server.got) == 2


def test_an_id_that_is_made_up_stays_until_they_are_turned_off(make, server, tmp_path):
    bare = tmp_path / "bare"
    one = make(root=bare)
    one.turn(True)
    assert one.id == "" and one.send_if_due(NOW)
    made_up = one.id
    assert len(made_up) == 10 and f"anonymous_id={made_up},major=9 " in server.got[0]
    again = make(root=bare)
    assert again.send_if_due(NOW + timedelta(days=2)) and again.id == made_up
    again.turn(False)
    assert again.id == "" and again.about()["sent"] == ""


def test_turned_off_while_they_are_sent_nothing_is_kept(make, server):
    one = make()
    one.turn(True)
    server.meanwhile = lambda: one.turn(False)
    assert one.send_if_due(NOW)
    one.turn(True)
    assert one.about()["sent"] == ""


def test_the_web_server_sends_them_by_itself_and_goes_on_after_an_error(monkeypatch, caplog):
    class Due:
        times = 0

        def send_if_due(self):
            self.times += 1
            if self.times == 1:
                raise RuntimeError("no such table")

    async def run(due):
        task = asyncio.create_task(pages.send_daily(due))
        async with asyncio.timeout(5):
            while due.times < 3:
                await asyncio.sleep(0.01)
        task.cancel()

    monkeypatch.setattr(pages, "FIRST_CHECK", 0)
    monkeypatch.setattr(pages, "CHECK_EVERY", 0.01)
    asyncio.run(run(Due()))
    assert caplog.text.count("couldn't be put together") == 1


def test_a_server_that_takes_forever_doesnt_end_the_sending(monkeypatch, caplog):
    caplog.set_level("INFO")
    let_go = threading.Event()

    class Dripping:
        times = 0

        def send_if_due(self):
            self.times += 1
            let_go.wait(5)

    async def run(due):
        task = asyncio.create_task(pages.send_daily(due))
        async with asyncio.timeout(4):
            while due.times < 2:
                await asyncio.sleep(0.01)
        task.cancel()
        let_go.set()

    monkeypatch.setattr(pages, "FIRST_CHECK", 0)
    monkeypatch.setattr(pages, "CHECK_EVERY", 0.01)
    monkeypatch.setattr(pages, "AT_MOST", 0.05)
    asyncio.run(run(Dripping()))
    assert "took too long" in caplog.text


def test_nothing_goes_out_from_a_mycodo_that_only_passes_for_an_installation(monkeypatch, tmp_path):
    """As a trial of the web interface does, to show the pages for updating."""
    monkeypatch.setattr(statistics.urllib.request, "urlopen", lambda *_, **__: pytest.fail("It was sent"))
    assert not statistics.runs_installed()
    with pytest.raises(OSError, match="wasn't installed"):
        statistics.send("a line\n")
    # An installation is a release's folder, with its Python in "venv"
    assert not statistics.runs_installed(str(tmp_path / "venv"))
    (tmp_path / INFO).write_text("{}", encoding="utf-8")
    assert statistics.runs_installed(str(tmp_path / "venv"))


def test_the_request_that_goes_out(monkeypatch):
    monkeypatch.setattr(statistics, "runs_installed", lambda: True)
    asked = []

    class Answer:
        status = 204

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

    def opened(request, timeout):
        asked.append((request, timeout))
        return Answer()

    monkeypatch.setattr(statistics.urllib.request, "urlopen", opened)
    statistics.send("a line\n")
    request, timeout = asked[0]
    assert request.get_method() == "POST" and request.data == b"a line\n" and timeout == statistics.TIMEOUT
    Answer.status = 200
    with pytest.raises(OSError, match="answered 200"):
        statistics.send("a line\n")
