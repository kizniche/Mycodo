"""The service that has a process for each module, without other users: see test_service.py for those."""

import os
import signal
import socket
import subprocess
import sys
import time

import pytest

from tests.isolation.clients import Guest, Service

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="A process copies itself on Linux only")

DEVICE, OTHER = "0b2f7a4e-5c1d-4e8a-9f3b-2d6c8e1a7b90", "1c3f7a4e-5c1d-4e8a-9f3b-2d6c8e1a7b91"


@pytest.fixture
def begin(tmp_path):
    """Starts the service. With the user IDs that are taken already."""
    started = []

    def begin(*taken):
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        words = [sys.executable, "-m", "tests.isolation.hosting", str(theirs.fileno()), str(tmp_path)]
        process = subprocess.Popen([*words, *map(str, taken)], pass_fds=[theirs.fileno()])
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
    with pytest.raises(RuntimeError, match="A user of the system has the user ID 70000"):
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
    assert guest.do("import resource; said = resource.getrlimit(resource.RLIMIT_CORE)") == "(0, 0)"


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
