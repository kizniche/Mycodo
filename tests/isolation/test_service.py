"""The service as systemd runs it, with a user ID for each copy: what test_host.py can't show.

It needs a system it's set up on. MYCODO_TEST_MODULES_SOCKET is the path of its socket
(MYCODO_TEST_MODULES_FIRST_ID its first user ID, when that isn't the usual one), and whoever runs
the tests is the one who may connect to it.
"""

import os
import socket
import time
from pathlib import Path

import pytest

from mycodo.isolation.libraries import python_version
from tests.isolation.clients import Guest, Service
from tests.isolation.packages import served, source, wheel

SOCKET = os.environ.get("MYCODO_TEST_MODULES_SOCKET")
pytestmark = pytest.mark.skipif(not SOCKET, reason="The service for modules isn't set up here")

DEVICE, OTHER = "0b2f7a4e-5c1d-4e8a-9f3b-2d6c8e1a7b90", "1c3f7a4e-5c1d-4e8a-9f3b-2d6c8e1a7b91"
# Runs a line, and says what kept it from it
TRY = "try:\n    {}\n    said = 'done'\nexcept (OSError, MemoryError) as error:\n    said = type(error).__name__"
REFUSED = ("PermissionError", "FileNotFoundError", "ProcessLookupError")
ENVIRONMENTS = ("test-shared", "test-own")


@pytest.fixture
def connect():
    connected = []

    def connect():
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        connection.settimeout(20)
        connection.connect(SOCKET)
        connected.append(Service(connection))
        return connected[-1]

    yield connect
    for service in connected:
        if service.connection.fileno() >= 0:
            for key in (DEVICE, OTHER):
                service.do("forget", key=key)
            for name in ENVIRONMENTS:
                service.do("forget", environment=name)
            service.connection.close()


@pytest.fixture
def service(connect):
    return connect()


def attempt(guest, line):
    return guest.do(TRY.format(line))


def test_each_has_a_user_of_its_own_and_no_rights(service):
    guests = [service.start(DEVICE), service.start(OTHER), service.start()]
    for guest in guests:
        assert guest.do("said = os.getresuid() + os.getresgid()") == str((guest.uid,) * 6)
        status = guest.do("said = open('/proc/self/status').read()")
        rights = dict(line.split(":\t") for line in status.splitlines() if line.startswith(("Cap", "NoNew")))
        del rights["CapBnd"]
        assert rights.pop("NoNewPrivs") == "1" and set(rights.values()) == {"0" * 16}
    assert len({guest.uid for guest in guests}) == 3


@pytest.mark.parametrize(
    "line",
    [
        "os.setuid(0)",
        "os.setresuid(-1, 70001, -1)",
        "os.setgroups([0])",
        "os.listdir('/etc/mycodo')",
        "os.listdir('/var/lib/mycodo')",
        "os.listdir('/run/mycodo')",
        "os.listdir('/home/' + 'kiz')",
        "os.listdir('/root')",
        "open('/etc/shadow').read()",
        "with open('/proc/self/oom_score_adj', 'w') as file: file.write('-900')",
        "os.listdir('../../devices')",
        "open('../../ids.json').read()",
        "open('../../ids.json', 'w')",
        "os.rename('../../ids.json', 'mine')",
        "__import__('socket').socket(1, 5).connect(" + repr(SOCKET) + ")",
    ],
)
def test_whats_not_a_modules_is_refused(service, line):
    assert attempt(service.start(DEVICE), line) in REFUSED


def test_the_systems_folders_cant_be_written(service):
    guest = service.start(DEVICE)
    for folder in ("/etc", "/usr", "/var/lib", "/run", "/opt"):
        assert attempt(guest, f"open('{folder}/mycodo-was-here', 'w')") in ("OSError", "PermissionError"), folder


def test_one_cant_reach_another(service):
    one, other = service.start(DEVICE), service.start(OTHER)
    pid, folder = other.do("open('mine', 'w').write('x'); said = f'{os.getpid()} {os.getcwd()}'").split()
    for line in (
        f"os.kill({pid}, 9)",
        f"os.kill({pid}, 0)",
        f"open('/proc/{pid}/mem', 'rb')",
        f"os.listdir('/proc/{pid}/fd')",
        f"open('/proc/{pid}/cmdline').read()",
        f"open('{folder}/mine').read()",
        f"os.listdir('{folder}')",
        "os.kill(os.getppid(), 9)",
    ):
        assert attempt(one, line) in REFUSED, line
    seen = one.do(
        "said = [open(f'/proc/{pid}/status').read().split('Uid:')[1].split()[0]"
        " for pid in os.listdir('/proc') if pid.isdigit()]"
    )
    assert set(eval(seen)) == {str(one.uid)}
    assert other.do("said = 1") == "1"


def test_the_shared_folders_are_small_and_cleaned_up(service):
    # With a share as large as all of it: this is about how much room there is for all
    guest = service.start(DEVICE, shared=200 * 2**20)
    for folder in ("/tmp", "/var/tmp", "/dev/shm"):
        assert attempt(guest, f"open('{folder}/left', 'wb').write(bytes(64 * 2**20))") == "OSError"
    service.do("end", copy=guest.number)
    other = service.start(OTHER)
    # The cleaning comes after the answer: the ID isn't used before it's done, and this has another
    again = service.start(DEVICE)
    for folder in ("/tmp", "/var/tmp", "/dev/shm"):
        assert again.do(f"said = os.path.exists('{folder}/left')") == "False"
    assert other.do("said = 1") == "1"


def test_a_device_has_a_share_of_the_shared_folders_and_no_more(service):
    """More than its share ends it, within seconds, and frees the room for the others."""
    guest, other = service.start(DEVICE), service.start(OTHER)
    assert attempt(other, "open('/tmp/theirs', 'wb').write(bytes(2 * 2**20))") == "done"
    # In a folder that's closed to everyone else, and to the service
    guest.do("os.mkdir('/dev/shm/mine', 0o700)")
    assert attempt(guest, "open('/dev/shm/mine/much', 'wb').write(bytes(3 * 2**20))") == "done"
    assert attempt(guest, "open('/tmp/more', 'wb').write(bytes(3 * 2**20))") == "done"
    why = service.why(guest)
    assert why.startswith("It had 6.") and "/tmp, /var/tmp, /dev/shm" in why and "can have 4.0 MB" in why
    # Gone with it, and the other's is still there
    time.sleep(0.5)
    assert other.do("said = sorted(os.listdir('/tmp') + os.listdir('/dev/shm'))") == "['theirs']"
    assert other.number not in service.ended


def test_a_devices_folder_has_a_limit(service):
    guest = service.start(DEVICE, folder=2**20)
    guest.do("os.mkdir('closed')")
    assert attempt(guest, "open('closed/much', 'wb').write(bytes(3 * 2**20))") == "done"
    guest.do("os.chmod('closed', 0)")
    why = service.why(guest)
    assert why.startswith("It had 3.") and "1.0 MB is the most" in why
    # Kept, for the module to deal with when it's started again
    again = service.start(DEVICE, folder=2**20)
    assert again.do("os.chmod('closed', 0o700)\nsaid = os.path.getsize('closed/much')") == str(3 * 2**20)
    # If it writes more then, it's ended within seconds, and not started again
    assert attempt(again, "open('more', 'wb').write(bytes(2 * 2**20))") == "done"
    assert "was started again to remove what it doesn't need, and wrote more" in service.why(again)
    with pytest.raises(RuntimeError, match="So it isn't started until there's less in /var/lib/.*/devices/"):
        service.start(DEVICE, folder=2**20)


def test_a_file_thats_deleted_and_still_open_counts(service):
    """The copy that counts looks at what the device's processes have open: it has the device's user ID."""
    guest = service.start(DEVICE, folder=2**20)
    assert guest.do("said = os.environ['TMPDIR'] == os.getcwd()") == "True"
    guest.do(
        "import builtins, tempfile\nbuiltins.kept = tempfile.TemporaryFile()\n"
        "kept.write(bytes(3 * 2**20))\nkept.flush()"
    )
    # Also of a program it started
    guest.do("subprocess.Popen(['sleep', '60'])")
    why = service.why(guest)
    assert why.startswith("It had 3.") and "1.0 MB is the most" in why


def test_one_with_a_process_that_cant_be_looked_at_is_counted_by_what_can_be_seen(service):
    """It isn't ended for that: programs that guard keys make themselves so."""
    guest = service.start(DEVICE, folder=2**20)
    guest.do("import ctypes\nctypes.CDLL(None).prctl(4, 0, 0, 0, 0)")
    looks = "said = subprocess.run(['ls', '/proc/%d/fd' % os.getpid()], capture_output=True).returncode"
    assert guest.do(looks) != "0"
    assert attempt(guest, "open('much', 'wb').write(bytes(3 * 2**20))") == "done"
    why = service.why(guest)
    assert why.startswith("It had 3.") and "1.0 MB is the most" in why


def test_the_shared_folders_take_only_so_many_files(service):
    """Each takes memory that no limit counts, whatever its size."""
    # With a share as large as all of it: this is about how many there's room for in all
    guest = service.start(DEVICE, shared=200 * 2**20)
    made = guest.do(
        "said = 0\ntry:\n    while said < 20_000:\n        open(f'/tmp/empty-{said}', 'w').close(); said += 1\n"
        "except OSError:\n    pass"
    )
    assert 8000 <= int(made) <= 8192


def test_a_module_goes_before_mycodo_when_memory_runs_out(service):
    """It can't make itself one of the last the system ends. No lower than the service itself, also by a
    program it starts, which the kernel lets write that of its own."""
    guest = service.start(DEVICE)
    assert guest.do("said = open('/proc/self/oom_score_adj').read().strip()") == "800"
    asks = "echo {} > /proc/self/oom_score_adj; cat /proc/self/oom_score_adj"
    run = "said = subprocess.run(['sh', '-c', {!r}], capture_output=True, text=True).stdout.strip()"
    for asked in (-900, 0, 299):
        assert guest.do(run.format(asks.format(asked))) == "800"
        assert attempt(guest, f"with open('/proc/self/oom_score_adj', 'w') as file: file.write('{asked}')") in REFUSED
    assert guest.do("said = open('/proc/self/oom_score_adj').read().strip()") == "800"


def test_a_crash_writes_nothing_to_the_disk(service):
    """Neither a file in its folder, nor to a program that collects crashes: the limit 1 keeps both from it."""
    guest = service.start(DEVICE)
    assert guest.do("import resource\nsaid = resource.getrlimit(resource.RLIMIT_CORE)") == "(1, 1)"
    # It can be looked at by its own user, or what it has open couldn't be counted
    assert guest.do("said = open('/proc/self/status').read().count('\\nUid:')") == "1"
    assert guest.do("said = len(os.listdir('/proc/self/fd')) > 0") == "True"
    with pytest.raises(EOFError):
        guest.do("os.abort()")
    service.why(guest)
    again = service.start(DEVICE)
    assert again.do("said = [name for name in os.listdir('.') if 'core' in name]") == "[]"


def test_whats_in_a_folder_another_made_is_removed_too(service):
    guest, other = service.start(DEVICE), service.start(OTHER)
    other.do("os.mkdir('/tmp/open')\nos.chmod('/tmp/open', 0o777)")
    guest.do("os.mkdir('/tmp/open/mine')")
    assert attempt(guest, "open('/tmp/open/mine/much', 'wb').write(bytes(3 * 2**20))") == "done"
    assert attempt(guest, "open('/tmp/open/more', 'wb').write(bytes(3 * 2**20))") == "done"
    assert "in the folders that all modules share" in service.why(guest)
    time.sleep(0.5)
    assert other.do("said = (os.listdir('/tmp'), os.listdir('/tmp/open'))") == "(['open'], [])"


def test_memory_that_no_limit_counts_cant_be_had(service):
    guest = service.start(DEVICE)
    asked = "import ctypes; libc = ctypes.CDLL(None, use_errno=True); said = (libc.{}, ctypes.get_errno())"
    for call in ("shmget(0, 4096, 0o1600)", "semget(0, 1, 0o1600)", "msgget(0, 0o1600)"):
        assert guest.do(asked.format(call)) == "(-1, 1)", call
    assert guest.do(asked.format("mq_open(b'/left', 0o102, 0o600, None)")).startswith("(-1, ")


def test_the_number_of_processes_has_a_limit_that_isnt_shared(service):
    guest, other = service.start(DEVICE), service.start(OTHER)
    started = guest.do(
        "said = 0\ntry:\n    while said < 500:\n        subprocess.Popen(['sleep', '60']); said += 1\n"
        "except OSError:\n    pass"
    )
    assert 40 < int(started) < 64
    assert int(other.do("said = subprocess.Popen(['sleep', '60']).pid"))
    began = time.monotonic()
    service.do("end", copy=guest.number)
    assert time.monotonic() - began < 2


def test_a_process_that_leaves_its_session_is_ended_too(service):
    guest = service.start(DEVICE)
    guest.do("said = subprocess.Popen(['setsid', '--fork', 'sleep', '61']).wait()")
    counted = "said = subprocess.run(['pgrep', '-cx', 'sleep'], capture_output=True, text=True).stdout.strip()"
    assert guest.do(counted) == "1"
    service.do("end", copy=guest.number)
    assert service.start(DEVICE).do(counted) == "0"


def test_one_that_wont_be_told_ends_with_the_connection(connect):
    service = connect()
    guest = service.start(DEVICE)
    guest.do("open('kept', 'w').write('x')")
    guest.send(Guest.doing("subprocess.Popen(['sh', '-c', 'trap \"\" TERM HUP; sleep 60']); time.sleep(60)"))
    began = time.monotonic()
    service.connection.close()
    assert guest.is_gone() and time.monotonic() - began < 2
    # The next connection starts the service again, with every device's ID and folder as they were
    again = connect().start(DEVICE)
    assert again.uid == guest.uid and again.do("said = os.listdir('.')") == "['kept']"


# Environments for libraries. These need uv in the service (MYCODO_UV in its unit, or an installed release).


def users_processes(uid):
    """The processes a user ID has, as whoever runs the tests sees them."""
    found = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            if Path(f"/proc/{pid}").stat().st_uid == uid:
                found.append(pid)
        except FileNotFoundError:
            pass
    return found


# What a library tries while it's installed. The last leaves a file where every module can write, and a
# process in a session of its own.
WHILE_INSTALLED = [
    "os.listdir('/etc/mycodo')",
    "os.listdir('{state}/devices')",
    "os.listdir('{state}/environments')",
    "open('{state}/ids.json').read()",
    "os.kill(1, 0)",
    "os.setuid(0)",
    "open('/tmp/left-by-a-build', 'w').close()",
    "subprocess.Popen(['sleep', '300'], start_new_session=True, stdin=-3, stdout=-3, stderr=-3)",
]


def while_installed(service):
    """Those lines, with the service's own folder in them."""
    module = service.start()
    state = Path(module.do("said = os.getcwd()")).parents[1]
    service.do("end", copy=module.number)
    return [line.format(state=state) for line in WHILE_INSTALLED]


@pytest.fixture
def index(service, tmp_path):
    """Libraries at an address the service can reach: it can't see the test's folder."""
    wheel(tmp_path, "plain-library", "1.0")
    wheel(tmp_path, "plain-library", "2.0")
    source(tmp_path, "built-here", "1.0", while_installed(service))
    with served(tmp_path) as address:
        yield {"find_links": [address], "only_these": True}


def built(service, name, *pins, index):
    said = service.do("build", environment=name).ask(do="build", pins=list(pins), index=index)
    assert said.get("built") is True, said
    service.do("seal", environment=name)
    return name


def test_an_environment_is_built_by_a_user_of_its_own_with_nothing_else_in_reach(service, index):
    if not service.do("about")["uv"]:
        pytest.skip("The service has no uv")
    built(service, "test-shared", "plain-library==1.0", "built-here==1.0", index=index)
    module, other = service.start(DEVICE, environment="test-shared"), service.start(OTHER)
    assert module.do("import plain_library; said = plain_library.VERSION") == "1.0"

    # The library's own code ran as a user that's neither module's, and could do nothing but build
    builder = int(module.do("import built_here; said = built_here.UID[0]"))
    assert module.do("import built_here; said = built_here.UID") == str((builder,) * 3)
    assert builder not in (module.uid, other.uid)
    tried = eval(module.do("import built_here; said = built_here.TRIED"))  # noqa: S307
    assert all(tried.pop(line) in REFUSED for line in while_installed(service)[:6]), tried
    assert set(tried.values()) == {"done"}
    # What it left is gone: the file, and the process
    assert module.do("said = os.path.exists('/tmp/left-by-a-build')") == "False"
    assert users_processes(builder) == []

    # It belongs to that user, and no module can change it
    where = module.do("import built_here; said = os.path.dirname(built_here.__file__)")
    assert module.do(f"said = os.stat({where!r}).st_uid") == str(builder)
    for line in (
        f"open({where!r} + '/plain_library.py', 'a')",
        f"open({where!r} + '/more.pth', 'w')",
        f"os.unlink({where!r} + '/plain_library.py')",
        f"os.chmod({where!r}, 0o777)",
        f"os.rename({where!r}, {where!r} + '-away')",
        f"os.mkdir({where!r} + '/../../../../../mine')",
    ):
        assert attempt(module, line) in REFUSED, line
        assert attempt(other, line) in REFUSED, line
    # The one without it doesn't have its libraries
    assert "No module" in other.do("try:\n import plain_library\nexcept ImportError as error:\n said = str(error)")


def test_each_environment_has_its_own_versions_and_is_gone_when_its_forgotten(service, index):
    if not service.do("about")["uv"]:
        pytest.skip("The service has no uv")
    built(service, "test-shared", "plain-library==1.0", index=index)
    built(service, "test-own", "plain-library==2.0", index=index)
    one = service.start(DEVICE, environment="test-shared")
    other = service.start(OTHER, environment="test-own")
    assert one.do("import plain_library; said = plain_library.VERSION") == "1.0"
    assert other.do("import plain_library; said = plain_library.VERSION") == "2.0"
    where = other.do("import plain_library; said = os.path.dirname(plain_library.__file__)")
    # A Python the module starts itself has the same, and nothing of Mycodo's
    asks = "import plain_library, sys; print(plain_library.VERSION, sys.prefix); import pydantic"
    ran = other.do(
        f"done = subprocess.run([__import__('sys').executable, '-c', {asks!r}], capture_output=True, text=True); "
        "said = done.stdout + done.stderr"
    )
    assert ran.splitlines()[0] == f"2.0 {Path(where).parents[2]}"
    assert "No module named 'pydantic'" in ran
    # Its libraries come after Python's own and before Debian's, and Mycodo's aren't there, in either
    system = "/usr/lib/python3/dist-packages"
    shared = where.replace("test-own", "test-shared")
    for module, own in ((other, [where]), (one, [shared]), (service.start(), [])):
        base, *path = eval(module.do("import sys; said = [sys.base_prefix, *sys.path]"))  # noqa: S307
        assert [folder for folder in path if "site-packages" in folder] == own
        if base == "/usr":
            assert path.index(system) == max(map(path.index, (*own, system)))
            assert path.index(f"/usr/lib/python{python_version()}") < min(map(path.index, (*own, system)))

    with pytest.raises(RuntimeError, match="A module still runs with the environment test-own"):
        service.do("forget", environment="test-own")
    service.do("end", copy=other.number)
    service.do("forget", environment="test-own")
    assert attempt(one, f"os.stat({where!r})") == "FileNotFoundError"
    assert "test-own" not in service.do("about")["environments"]
    assert one.do("import plain_library; said = plain_library.VERSION") == "1.0"
