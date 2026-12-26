"""The service that has a process for each module, without other users: see test_service.py for those."""

import json
import os
import platform
import re
import signal
import socket
import subprocess
import sys
import threading
import time

import pytest

from tests.isolation.clients import Guest, Service

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="A process copies itself on Linux only")

DEVICE, OTHER = "0b2f7a4e-5c1d-4e8a-9f3b-2d6c8e1a7b90", "1c3f7a4e-5c1d-4e8a-9f3b-2d6c8e1a7b91"


@pytest.fixture
def begin(tmp_path):
    """Starts the service. With the user IDs that are taken already."""
    started = []

    def begin(*taken, first=70000, **watch):
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        words = [sys.executable, "-m", "tests.isolation.hosting", str(theirs.fileno()), str(tmp_path)]
        everyone = shared(tmp_path)
        everyone.mkdir(exist_ok=True)
        environment = {
            **os.environ,
            "MYCODO_FIRST_ID": str(first),
            "MYCODO_TEST_WATCH": json.dumps(watch),
            "MYCODO_TEST_SHARED": str(everyone),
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


def shared(tmp_path):
    """The folder that stands in for the ones every module can write in."""
    return tmp_path.with_name(tmp_path.name + "-everyone")


def is_there(pid):
    try:
        with open(f"/proc/{pid}/stat") as file:
            return file.read().rsplit(") ", 1)[1][0] != "Z"
    except FileNotFoundError:
        return False


def test_a_device_keeps_its_id_and_its_folder(begin, tmp_path):
    service = begin()
    first, other = service.start(DEVICE), service.start(OTHER)
    assert (first.uid, other.uid) == (70000, 70001)
    assert first.do("open('kept', 'w').write('x'); said = os.getcwd()") == str(tmp_path / "devices/70000")
    assert first.do("said = os.environ['TMPDIR'] == os.getcwd() and 'PWD' not in os.environ") == "True"
    service.do("end", copy=first.number)
    again = service.start(DEVICE)
    assert again.uid == 70000 and again.do("said = os.path.exists('kept')") == "True"
    # Also for the next service
    service.connection.close()
    assert service.process.wait(10) == 0
    assert begin().start(OTHER).uid == 70001


def test_a_user_of_the_systems_id_isnt_given(begin):
    service = begin(70000, 70002)
    assert [service.start(key).uid for key in (DEVICE, OTHER)] == [70001, 70003]


def test_an_id_that_is_a_users_by_now_isnt_used(begin):
    first = begin()
    first.start(DEVICE)
    first.connection.close()
    first.process.wait(10)
    with pytest.raises(RuntimeError, match="A user or group of the system has the ID 70000"):
        begin(70000).start(DEVICE)


def test_one_device_has_one_copy(service):
    service.start(DEVICE)
    with pytest.raises(RuntimeError, match="running already"):
        service.start(DEVICE)
    with pytest.raises(RuntimeError, match="isn't a device's ID"):
        service.start("../../etc")


def test_ending_one_ends_all_it_started_and_no_other(service):
    first, other = service.start(DEVICE), service.start(OTHER)
    child = int(first.do("said = subprocess.Popen(['sleep', '60']).pid"))
    first.send(Guest.doing("while True: pass"))
    began = time.monotonic()
    service.do("end", copy=first.number)
    assert time.monotonic() - began < 2 and not is_there(child) and first.is_gone()
    assert other.do("said = 1") == "1" and service.ended == {}
    # One that's gone already
    assert service.do("end", copy=first.number) == {"id": service.number}


@pytest.mark.parametrize(
    ("code", "why"),
    [
        ("os._exit(3)", "ended by itself (with 3)"),
        ("os.kill(os.getpid(), signal.SIGSEGV)", "a segmentation fault"),
        ("os.kill(os.getpid(), signal.SIGUSR2)", "SIGUSR2"),
    ],
)
def test_one_that_ends_by_itself_is_told_with_why(service, code, why):
    guest = service.start(DEVICE)
    child = int(guest.do("said = subprocess.Popen(['sleep', '60']).pid"))
    guest.send(Guest.doing(code))
    assert why in service.why(guest)
    # And can be started again at once: what it left is ended first
    assert service.start(DEVICE).uid == guest.uid and not is_there(child)


def test_short_copies_have_ids_of_their_own_and_leave_nothing(service, tmp_path):
    device, one, two = service.start(DEVICE), service.start(), service.start()
    assert [one.uid, two.uid] == [75000, 75001]
    one.do("os.makedirs('a/b'); open('a/b/c', 'w').write('x'); os.chmod('a/b', 0); os.chmod('a', 0)")
    for guest in (one, two):
        service.do("end", copy=guest.number)
    # Every other ID has its turn first
    assert service.start().uid == 75002
    until = time.monotonic() + 10
    while (left := os.listdir(tmp_path / "short")) != ["75002"] and time.monotonic() < until:
        time.sleep(0.01)
    assert left == ["75002"] and device.do("said = 1") == "1"


def test_forgetting_a_device_removes_what_it_wrote_and_frees_its_id(service, tmp_path):
    guest = service.start(DEVICE)
    guest.do("os.mkdir('a'); open('a/b', 'w').write('x')")
    service.do("forget", key=DEVICE)
    assert guest.is_gone() and os.listdir(tmp_path / "devices") == []
    service.do("forget", key=DEVICE)
    again = service.start(OTHER)
    assert again.uid == 70000 and again.do("said = os.listdir('.')") == "[]"


def test_a_device_that_is_added_again_at_once_starts_anew(service):
    service.start(DEVICE).do("open('mine', 'w').write('x')")
    forgotten, started = service.order("forget", key=DEVICE), service.order("start", key=DEVICE)
    assert service.answer(forgotten) == {"id": forgotten}
    again = service.answer(started).load()
    assert again.do("said = os.listdir('.')") == "[]"
    # Its ID is its own: another device has another
    assert service.start(OTHER).uid != again.uid


def test_a_start_that_waits_is_refused_when_the_device_is_deleted(service, tmp_path):
    guest = service.start(DEVICE)
    orders = [("end", {"copy": guest.number}), ("start", {"key": DEVICE}), ("forget", {"key": DEVICE})]
    ended, started, forgotten = (service.order(do, **given) for do, given in orders)
    assert "ended or deleted before it could start" in service.refused(started)
    assert service.answer(ended) == {"id": ended} and service.answer(forgotten) == {"id": forgotten}
    assert os.listdir(tmp_path / "devices") == []
    assert service.start(DEVICE).do("said = 1") == "1"


def test_only_one_start_can_wait(service):
    guest = service.start(DEVICE)
    service.order("end", copy=guest.number)
    first, second = service.order("start", key=DEVICE), service.order("start", key=DEVICE)
    assert "running already, or about to" in service.refused(second)
    again = service.answer(first).load()
    service.do("end", copy=again.number)
    # Nothing is left that would start another
    assert service.start(DEVICE).do("said = 1") == "1"


def test_a_new_id_has_nothing_of_another_devices(begin, tmp_path):
    first = begin()
    first.start(DEVICE).do("os.mkdir('a'); open('a/secret', 'w').write('x')")
    first.connection.close()
    first.process.wait(10)
    # As after a power cut that took the list
    (tmp_path / "ids.json").unlink()
    other = begin().start(OTHER)
    assert other.uid == 70000 and other.do("said = os.listdir('.')") == "[]"


def test_a_list_of_ids_that_cant_be_read_is_said_and_kept(begin, tmp_path):
    (tmp_path / "ids.json").write_text('{"half')
    service = begin()
    with pytest.raises(RuntimeError, match="can't be read"):
        service.start(DEVICE)
    assert (tmp_path / "ids.json").read_text() == '{"half'
    # What has no ID of its own to lose goes on
    assert service.start().do("said = 1") == "1"


def test_short_copies_never_have_a_devices_id(begin):
    first = begin()
    assert first.start(DEVICE).uid == 70000
    first.connection.close()
    first.process.wait(10)
    # The first ID is another now, so the short copies' IDs begin where the device's is
    service = begin(first=65000)
    assert [service.start().uid, service.start(DEVICE).uid, service.start(OTHER).uid] == [70001, 70000, 65000]


@pytest.mark.parametrize(
    "order",
    [
        {"do": "start", "limits": {"colour": 1}},
        {"do": "start", "limits": {"memory": None}},
        {"do": "start", "limits": 3},
        {"do": "end"},
        {"do": "end", "copy": "x"},
        {"do": "forget"},
        {"do": "only", "keys": [1]},
        {"do": ["start"]},
        {},
    ],
)
def test_an_order_that_makes_no_sense_is_the_end_of_nothing(service, order):
    guest = service.start(DEVICE)
    assert service.refused(service.order(**{"do": None, **order}))
    service.connection.send(b"[1")
    service.connection.send(b"[1]")
    assert guest.do("said = 1") == "1" and service.start(OTHER).do("said = 1") == "1"


def test_devices_that_were_deleted_without_it_are_forgotten(begin, tmp_path):
    first = begin()
    for key in (DEVICE, OTHER):
        first.start(key).do("open('mine', 'w').write('x')")
    first.connection.close()
    first.process.wait(10)
    service = begin()
    service.do("only", keys=[OTHER, "one-that-never-ran"])
    assert service.start(OTHER).do("said = os.listdir('.')") == "['mine']"
    # The deleted one's order comes first, as it was asked for first
    service.do("forget", key=DEVICE)
    assert os.listdir(tmp_path / "devices") == ["70001"]


def test_a_groups_id_isnt_given_either(monkeypatch):
    from mycodo.isolation import fence

    monkeypatch.setattr(fence.grp, "getgrgid", lambda gid: "a group" if gid == 70000 else {}[gid])
    assert [fence.Fence().is_free(uid) for uid in (0, 70000, 70001)] == [False, False, True]


def test_what_a_service_left_behind_is_removed_before_the_id_is_used(begin, tmp_path):
    (tmp_path / "short/75000").mkdir(parents=True)
    (tmp_path / "short/75000/others").write_text("x")
    guest = begin().start()
    assert guest.uid == 75000 and guest.do("said = os.listdir('.')") == "[]"


def test_the_limits_are_kept(service):
    guest = service.start(DEVICE, memory=150 * 2**20, file=2**20)
    refuses = (
        "try:\n    {}\n    said = 'done'\nexcept (MemoryError, OSError) as error:\n    said = type(error).__name__"
    )
    assert guest.do(refuses.format("x = bytearray(200 * 2**20)")) == "MemoryError"
    assert guest.do(refuses.format("open('big', 'wb').write(bytes(2 * 2**20))")) == "OSError"
    # Not 0, with which a crash still goes to a program that collects them
    assert guest.do("import resource; said = resource.getrlimit(resource.RLIMIT_CORE)") == "(1, 1)"


def test_a_copy_has_nothing_of_the_services(service):
    service.start(OTHER)
    guest = service.start(DEVICE)
    found = guest.do(
        "listed = ['/proc/self/fd/' + one for one in os.listdir('/proc/self/fd')]\n"
        "said = sorted(os.readlink(one).split(':')[0] for one in listed if os.path.lexists(one))"
    )
    assert found == "['/dev/null', '/dev/null', '/dev/null', 'socket']"


def test_every_copy_ends_with_the_daemons_connection(service):
    guest = service.start(DEVICE)
    pids = [int(pid) for pid in guest.do("said = f\"{os.getpid()} {subprocess.Popen(['sleep', '60']).pid}\"").split()]
    guest.send(Guest.doing("while True: pass"))
    service.connection.close()
    assert service.process.wait(10) == 0
    until = time.monotonic() + 5
    while any(is_there(pid) for pid in pids) and time.monotonic() < until:
        time.sleep(0.01)
    assert not any(is_there(pid) for pid in pids)


def test_many_are_started_and_ended_at_the_same_time(service):
    keys = [f"device-{number}" for number in range(12)]
    for _ in range(3):
        numbers = [service.order("start", key=key) for key in keys]
        guests = [service.answer(number).load() for number in numbers]
        assert [guest.uid for guest in guests] == list(range(70000, 70012))
        for number in [service.order("end", copy=guest.number) for guest in guests]:
            service.answer(number)


def test_a_copy_ends_with_its_own_connection_too(service):
    guest = service.start(DEVICE)
    service.process.send_signal(signal.SIGKILL)
    service.process.wait(10)
    # Under systemd its whole group is ended. Here the copy goes on, until its own connection closes.
    pid = int(guest.do("said = os.getpid()"))
    guest.reading.close()
    guest.connection.close()
    until = time.monotonic() + 5
    while is_there(pid) and time.monotonic() < until:
        time.sleep(0.01)
    assert not is_there(pid)


def test_nothing_but_pythons_own_libraries_is_loaded():
    """Every copy has what the service has in its memory: a library of Mycodo's there would be the version a
    module gets, whatever it asked for."""
    code = "import sys; before = set(sys.modules); import mycodo.isolation.host, mycodo.isolation.guest"
    code += "; print(*{name.partition('.')[0] for name in set(sys.modules) - before})"
    loaded = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.split()
    assert set(loaded) - sys.stdlib_module_names == {"mycodo"}


# Looks often, so that a test doesn't wait
OFTEN = {"every": 0.1, "folders": 0.2}
WRITES = "open({!r}, 'wb').write(bytes({}))"
# Goes on writing, 4 MB a second
KEEPS_WRITING = """
import threading
def write():
    number = 0
    while True:
        number += 1
        with open(f"more-{number}", "wb") as file:
            file.write(bytes(200_000))
        time.sleep(0.05)
threading.Thread(target=write, daemon=True).start()
"""


def test_a_device_with_too_much_in_its_folder_is_ended_and_says_so(begin, tmp_path):
    service = begin(**OFTEN)
    guest, other = service.start(DEVICE, folder=2**20), service.start(OTHER, folder=2**20)
    other.do(WRITES.format("some", 500_000))
    guest.do("os.mkdir('inside')\n" + WRITES.format("inside/much", 3 * 2**20))
    why = service.why(guest)
    # Not how much: it can be counted while it's still writing
    assert "each counts as 4 KB at least), and 1.0 MB is the most" in why and why.startswith("It had ")
    # What it wrote is the user's, and stays
    assert (tmp_path / "devices" / str(guest.uid) / "inside/much").stat().st_size == 3 * 2**20
    # Started again, it's there to remove what it doesn't need
    again = service.start(DEVICE, folder=2**20)
    again.do("os.unlink('inside/much')")
    time.sleep(1)
    # And the one that kept to its limit was never ended
    assert again.do("said = 1") == "1" and other.do("said = 1") == "1" and not service.ended.get(other.number)
    # With that it's a device like any other again, which is only counted when it could be past its limit
    again.do(WRITES.format("little", 600_000))
    time.sleep(1)
    assert again.do("said = 1") == "1"


def test_a_folders_limit_holds_however_often_the_device_is_started(begin, tmp_path):
    """One that's past its limit is started to remove something. If it writes more, it isn't started again."""
    service = begin(**OFTEN, more=2**19)
    guest = service.start(DEVICE, folder=2**20)
    folder = tmp_path / "devices" / str(guest.uid)
    guest.do(WRITES.format("first", 3 * 2**20))
    assert "1.0 MB is the most. What's in the folder is kept" in service.why(guest)
    # What starting writes is allowed for
    again = service.start(DEVICE, folder=2**20)
    again.do(WRITES.format("little", 100_000))
    time.sleep(1)
    assert again.do("said = 1") == "1"
    again.do(WRITES.format("second", 3 * 2**20))
    why = service.why(again)
    assert "1.0 MB is the most. It was started again to remove what it doesn't need, and wrote more" in why
    for _ in range(3):
        with pytest.raises(RuntimeError, match=r"wrote more. So it isn't started until there's less in .*/devices/"):
            service.start(DEVICE, folder=2**20)
    assert sorted(one.name for one in folder.iterdir()) == ["first", "little", "second"]
    # With less than the first time, it's started once more, and with no more than it may have it's as it was
    (folder / "second").unlink()
    once_more = service.start(DEVICE, folder=2**20)
    once_more.do("os.unlink('first')")
    time.sleep(1)
    once_more.do(WRITES.format("some", 600_000))
    time.sleep(1)
    assert once_more.do("said = 1") == "1" and once_more.number not in service.ended


def test_one_that_ends_by_itself_doesnt_get_past_its_limit_either(begin, tmp_path):
    """What's in a device's folder is counted before each start, whatever ended it the time before."""
    service = begin(**OFTEN)
    for _ in range(2):
        guest = service.start(DEVICE, folder=2**20)
        with pytest.raises(EOFError):
            guest.do("number = len(os.listdir('.'))\nopen(f'file-{number}', 'wb').write(bytes(2**21))\nos._exit(3)")
        service.why(guest)
    # The second had more than it may when it was started, and more yet when it ended
    with pytest.raises(RuntimeError, match="So it isn't started until"):
        service.start(DEVICE, folder=2**20)


def test_a_file_thats_deleted_and_still_open_counts(begin):
    """As Python's own temporary files are: they're in the device's folder, which is where its TMPDIR is."""
    # A file without a name takes no room that the stand-in for the disk tells of: counted now and then
    service = begin(**OFTEN, seldom=0.3)
    guest = service.start(DEVICE, folder=2**20)
    guest.do(
        "import builtins, tempfile\nbuiltins.kept = tempfile.TemporaryFile()\n"
        "kept.write(bytes(3 * 2**20))\nkept.flush()\nsaid = os.listdir('.')"
    )
    why = service.why(guest)
    assert why.startswith("It had ") and "1.0 MB is the most" in why


def test_one_with_a_process_that_cant_be_looked_at_isnt_ended_for_that(begin):
    """Programs that guard keys make themselves so. What can be seen of the device is counted as ever."""
    if os.getuid() == 0:
        pytest.skip("root can look at every process")
    service = begin(**OFTEN, seldom=0.3)
    guest = service.start(DEVICE, folder=2**20)
    guest.do("import ctypes\nctypes.CDLL(None).prctl(4, 0, 0, 0, 0)")
    time.sleep(1.5)
    assert guest.do("said = 1") == "1" and guest.number not in service.ended
    guest.do(WRITES.format("much", 3 * 2**20))
    assert "1.0 MB is the most" in service.why(guest)


HIDES = "import ctypes\nctypes.CDLL(None).prctl(4, 0, 0, 0, 0)"


@pytest.fixture
def unseen(tmp_path):
    """Has the stand-in's disk lose room that no device is seen to write: so many bytes, so often."""
    over, threads = threading.Event(), []

    def fill(much, every):
        written = 0
        while True:
            written += much
            (tmp_path / "written-unseen.new").write_text(str(written))
            os.replace(tmp_path / "written-unseen.new", tmp_path / "written-unseen")
            if every is None or over.wait(every):
                return

    def start(much, every=None):
        threads.append(threading.Thread(target=fill, args=(much, every)))
        threads[-1].start()

    yield start
    over.set()
    for thread in threads:
        thread.join()


def test_one_with_a_process_that_cant_be_looked_at_goes_first_when_the_disk_fills_unseen(begin, unseen):
    if os.getuid() == 0:
        pytest.skip("root can look at every process")
    service = begin(**OFTEN, keep_free=2 * 10**12, unseen=1.0)
    hides, other = service.start(DEVICE), service.start(OTHER)
    hides.do(HIDES)
    # A disk that's nearly full and stays as it is ends nobody. Nor does one that loses room once, however
    # much, as a disk with a database on it does all the time: it has to go on.
    time.sleep(1.5)
    unseen(50 * 2**20)
    time.sleep(3.5)
    assert hides.do("said = 1") == "1" and hides.number not in service.ended
    # One that goes on filling while no device is seen writing ends the one that could be writing unseen
    began = time.monotonic()
    unseen(2**20, 0.05)
    why = service.why(hides)
    assert "seconds, while no module is seen writing" in why and "can't be looked at" in why
    # Not at once: only what goes on for a while
    assert time.monotonic() - began >= 1.0
    assert other.do("said = 1") == "1" and other.number not in service.ended


def test_those_with_a_process_that_cant_be_looked_at_are_ended_one_at_a_time(begin, unseen):
    """Whether the disk still gets fuller without the one that was ended takes as long to see again."""
    if os.getuid() == 0:
        pytest.skip("root can look at every process")
    service = begin(**OFTEN, keep_free=2 * 10**12, unseen=1.0)
    hiding = [service.start(key) for key in (DEVICE, OTHER, "a-third")]
    for guest in hiding:
        guest.do(HIDES)
    unseen(2**20, 0.05)
    ended = []
    for guest in hiding:
        service.why(guest)
        ended.append(time.monotonic())
    assert ended[1] - ended[0] >= 1.9 and ended[2] - ended[1] >= 1.9


def test_on_a_disk_filled_to_the_brim_one_that_cant_be_looked_at_is_ended_at_once(begin, unseen, tmp_path):
    """With nothing left there's nothing more to lose, so there's no waiting to see it lose more."""
    if os.getuid() == 0:
        pytest.skip("root can look at every process")
    # The time it takes to see a disk go on losing room is longer than this test
    service = begin(**OFTEN, keep_free=2 * 10**12, unseen=60, brim=10**11)
    hiding, other = [service.start(DEVICE), service.start(OTHER)], service.start("a-third")
    for guest in hiding:
        guest.do(HIDES)
    time.sleep(1)
    began = time.monotonic()
    unseen(95 * 10**10)
    why = service.why(hiding[0])
    assert why.startswith("The disk has next to no room left (") and "can't be looked at" in why
    first = time.monotonic()
    assert first - began < 3
    # That gave no room, so the next is ended too, after the others' speed was measured again
    service.why(hiding[1])
    assert time.monotonic() - first >= 0.15
    time.sleep(1)
    assert other.do("said = 1") == "1" and other.number not in service.ended


def test_on_a_disk_filled_to_the_brim_the_next_isnt_ended_when_the_first_gave_room(begin, unseen, tmp_path):
    if os.getuid() == 0:
        pytest.skip("root can look at every process")
    service = begin(**OFTEN, keep_free=2 * 10**12, unseen=60, brim=10**11)
    hiding = [service.start(DEVICE), service.start(OTHER)]
    for guest in hiding:
        guest.do(HIDES)
    time.sleep(1)
    unseen(95 * 10**10)
    service.why(hiding[0])
    # What it had open is gone with it: still next to no room, but more than before
    (tmp_path / "written-unseen").write_text(str(94 * 10**10))
    time.sleep(2.5)
    assert hiding[1].do("said = 1") == "1" and hiding[1].number not in service.ended
    # Until more is lost again
    (tmp_path / "written-unseen").write_text(str(96 * 10**10))
    assert "The disk has next to no room left" in service.why(hiding[1])


def test_one_thats_seen_writing_is_ended_and_not_one_that_cant_be_looked_at(begin):
    if os.getuid() == 0:
        pytest.skip("root can look at every process")
    service = begin(**OFTEN, keep_free=2 * 10**12, unseen=1.0)
    hides, writer = service.start(DEVICE), service.start(OTHER)
    hides.do(HIDES)
    # Long enough for the disk to have been quiet for a while before the writing begins
    time.sleep(2)
    writer.do(KEEPS_WRITING)
    assert "this one was writing the most" in service.why(writer)
    time.sleep(2.5)
    assert hides.do("said = 1") == "1" and hides.number not in service.ended


def test_files_without_content_count_too(begin):
    """Each takes one of the disk's file numbers, of which there aren't without end."""
    service = begin(**OFTEN, seldom=0.3)
    guest = service.start(DEVICE, folder=2**20)
    guest.do("for number in range(400):\n    open(f'empty-{number}', 'w').close()")
    why = service.why(guest)
    # More than 256 of them, at whichever moment it was counted
    assert re.match(r"It had 1\.\d MB in its folder \(in \d{3} files and folders; each counts as 4 KB at least\)", why)


def test_a_device_with_too_much_where_everyone_writes_is_ended_and_says_so(begin, tmp_path):
    service = begin(**OFTEN)
    guest = service.start(DEVICE, shared=2**20)
    everyone = shared(tmp_path)
    guest.do(WRITES.format(str(everyone / "little"), 500_000))
    time.sleep(0.6)
    assert guest.do("said = 1") == "1"
    guest.do(f"os.mkdir({str(everyone / 'mine')!r})\n" + WRITES.format(str(everyone / "mine/much"), 2**20))
    why = service.why(guest)
    assert why.startswith("It had 1.") and "in the folders that all modules share" in why
    assert "where a device can have 1.0 MB" in why


def test_with_a_disk_thats_nearly_full_the_one_that_writes_most_is_ended(begin, tmp_path):
    # Less room than is kept free, from the start
    service = begin(**OFTEN, keep_free=2 * 10**12)
    writer, little, idle = service.start(DEVICE), service.start(OTHER), service.start("a-third")
    writer.do(KEEPS_WRITING)
    little.do(KEEPS_WRITING.replace("200_000", "20_000"))
    why = service.why(writer)
    assert why.startswith("The disk is nearly full") and "this one was writing the most" in why
    # Then the next that writes, and never one that doesn't
    assert "The disk is nearly full" in service.why(little)
    time.sleep(1)
    assert idle.do("said = 1") == "1" and idle.number not in service.ended
    # Started again, it's there to remove. What it writes now ends it, for writing the most or for having more
    # than a little more than it had, whichever is seen first, and with that much more it isn't started.
    reasons = ("this one was writing the most", "It was started again to remove what it doesn't need, and wrote more")
    with pytest.raises(RuntimeError, match="until there's less in .*, or the disk has room again"):
        for _ in range(12):
            again = service.start(DEVICE)
            again.do(KEEPS_WRITING)
            assert any(reason in service.why(again) for reason in reasons)
    held = sum(one.stat().st_size for one in (tmp_path / "devices" / str(writer.uid)).iterdir())
    time.sleep(0.5)
    assert held == sum(one.stat().st_size for one in (tmp_path / "devices" / str(writer.uid)).iterdir())


def test_a_disk_that_stays_full_isnt_counted_at_every_look(begin):
    """When something else has filled the disk, that can be so for days."""
    service = begin(**OFTEN, keep_free=2 * 10**12)
    guest = service.start(DEVICE)
    time.sleep(3)
    # Each copy has a number: 30 looks, and a count at 2 for how fast it writes, then at 4, 8 and every 6
    assert service.start().number <= 10 and guest.do("said = 1") == "1"


def test_a_disk_that_something_else_fills_ends_no_device(begin):
    service = begin(**OFTEN, keep_free=2 * 10**12)
    guest = service.start(DEVICE)
    # A line now and then isn't what fills a disk
    guest.do(KEEPS_WRITING.replace("200_000", "100").replace("0.05", "0.5"))
    time.sleep(1.5)
    assert guest.do("said = 1") == "1" and guest.number not in service.ended


def test_what_cant_be_counted_twice_in_a_row_is_ended(begin, tmp_path):
    service = begin(**OFTEN)
    guest = service.start(DEVICE)
    time.sleep(0.5)
    # From now on no copy can be made, so no count comes back. Counted is only what could be past its limit.
    (tmp_path / "no-copies").write_text("")
    guest.do(WRITES.format(str(shared(tmp_path) / "much"), 5 * 2**20))
    assert "couldn't be counted in 10 seconds, twice in a row" in service.why(guest)


def test_a_device_that_writes_little_isnt_counted(begin, tmp_path):
    """Nothing is counted that can't be past a limit: a count is a process."""
    service = begin(**OFTEN)
    guest = service.start(DEVICE)
    guest.do(WRITES.format("some", 100_000))
    time.sleep(1.5)
    # Each copy has a number: the device's, and the one that's started now
    assert service.start().number == 2 and guest.do("said = 1") == "1"


def test_a_share_is_counted_again_only_when_it_could_be_past(begin, tmp_path):
    """Devices that keep a little where everyone writes aren't counted every two seconds for it."""
    service = begin(**OFTEN)
    guest = service.start(DEVICE, shared=2 * 2**20)
    guest.do(WRITES.format(str(shared(tmp_path) / "mine"), 2**20))
    time.sleep(0.6)
    # Each copy has a number. The ones started to see the number are kept, as one that ends is cleaned up
    # after by a copy too.
    kept = [service.start()]
    assert kept[-1].number == 2
    # Others have enough there now for all of it to be more than one may have: counted, once
    (tmp_path / "others-have").write_text(str(3 * 2**20))
    time.sleep(1)
    kept.append(service.start())
    assert kept[-1].number == 4
    # And again when there's more by half of what it has left
    (tmp_path / "others-have").write_text(str(3 * 2**20 + 600_000))
    time.sleep(1)
    kept.append(service.start())
    assert kept[-1].number == 6 and guest.do("said = 1") == "1" and guest.number not in service.ended


def test_whats_counted(tmp_path, monkeypatch):
    """Every file once, in folders however deep and closed, and no link followed."""
    from mycodo.isolation import fence

    folder, everyone, outside = tmp_path / "device", tmp_path / "everyone", tmp_path / "outside"
    for one in (folder, everyone, outside):
        one.mkdir()
    (outside / "big").write_bytes(bytes(8 * 2**20))
    (folder / "one").write_bytes(bytes(2**20))
    os.link(folder / "one", folder / "again")
    os.symlink(outside / "big", folder / "link")
    os.symlink(outside, folder / "folder-link")
    (folder / "closed").mkdir()
    (folder / "closed/inside").write_bytes(bytes(2**20))
    (folder / "closed").chmod(0)
    (folder / "no-entry").mkdir()
    (folder / "no-entry/inside").write_bytes(bytes(2**20))
    (folder / "no-entry").chmod(0o400)
    # Deeper than a path can be long
    here = os.open(".", os.O_RDONLY)
    try:
        os.chdir(folder)
        for _ in range(25):
            os.mkdir("d" * 200)
            os.chdir("d" * 200)
        with open("deep", "wb") as file:
            file.write(bytes(2**20))
    finally:
        os.fchdir(here)
    (everyone / "mine").write_bytes(bytes(2**20))
    try:
        found = fence.measure(folder, True, (everyone, tmp_path / "not-there"))
    finally:
        os.fchdir(here)
        os.close(here)
    assert 4 * 2**20 <= found["folder"] < 4.5 * 2**20
    assert 2**20 <= found["shared"] < 1.1 * 2**20
    # A file with two names once, the links themselves, and the folders
    assert found["files"] == 33 and not found["hidden"]
    # Closed again, as they were
    assert (folder / "closed").stat().st_mode & 0o777 == 0 and (folder / "no-entry").stat().st_mode & 0o777 == 0o400
    for name in ("closed", "no-entry"):
        (folder / name).chmod(0o700)
    # Only the folders that everyone can write in, when the device's own isn't due
    here = os.open(".", os.O_RDONLY)
    try:
        assert fence.measure(folder, False, (everyone,))["folder"] is None
    finally:
        os.fchdir(here)
        os.close(here)


def test_whats_counted_of_what_processes_have_open(tmp_path):
    """A file without a name is on the disk as long as a program has it open."""
    from mycodo.isolation import fence

    folder, everyone = tmp_path / "device", tmp_path / "everyone"
    folder.mkdir()
    everyone.mkdir()
    (folder / "named").write_bytes(bytes(2**20))
    code = (
        "import os, sys, tempfile, time\n"
        "kept = tempfile.TemporaryFile(dir=sys.argv[1])\nkept.write(bytes(2 * 2**20))\nkept.flush()\n"
        "named = open(os.path.join(sys.argv[1], 'named'))\nagain = os.dup(kept.fileno())\n"
        "if sys.argv[2] == 'hide':\n    import ctypes\n    ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)\n"
        "print('ready', flush=True)\n"
        # Its first thread ends and another goes on: by the kernel's call, as Python's own would end them all
        "if sys.argv[2] == 'first thread gone':\n"
        "    import ctypes, platform, threading\n"
        "    threading.Thread(target=time.sleep, args=(60,)).start()\n"
        "    ctypes.CDLL(None).syscall({'x86_64': 60, 'aarch64': 93}[platform.machine()], 0)\n"
        "time.sleep(60)"
    )
    here = os.open(".", os.O_RDONLY)
    seen, hidden, headless = (
        # Without what the tests keep of what's printed, which is such a file too
        subprocess.Popen(
            [sys.executable, "-c", code, str(folder), how],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        for how in ("show", "hide", "first thread gone")
    )
    try:
        assert seen.stdout.readline() == b"ready\n" and hidden.stdout.readline() == b"ready\n"
        # Once, though it's open twice, and not the one that has a name: that was counted in the folder
        found = fence.measure(folder, True, (everyone,), (seen.pid, os.getpid(), 2**22 - 1))
        assert 3 * 2**20 <= found["folder"] < 3.1 * 2**20 and found["files"] == 2 and not found["hidden"]
        if os.getuid():
            assert fence.measure(folder, True, (everyone,), (hidden.pid,))["hidden"]
        # One whose first thread has ended is looked at through another of its threads
        if platform.machine() in ("x86_64", "aarch64"):
            assert headless.stdout.readline() == b"ready\n"
            for _ in range(50):
                if not os.access(f"/proc/{headless.pid}/fd", os.R_OK):
                    break
                time.sleep(0.1)
            assert headless.poll() is None and not os.access(f"/proc/{headless.pid}/fd", os.R_OK)
            found = fence.measure(folder, True, (everyone,), (headless.pid,))
            assert 3 * 2**20 <= found["folder"] < 3.1 * 2**20 and not found["hidden"]
    finally:
        os.fchdir(here)
        os.close(here)
        for one in (seen, hidden, headless):
            one.kill()
            one.wait()
            one.stdout.close()
