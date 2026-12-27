"""Environments for the libraries of users' modules: what the service does for them, without other users.

Most of these use a stand-in for uv, as they're about the service. The ones at the end use uv itself, with
libraries that are made here, so no network is needed.
"""

import importlib.util
import json
import os
import shutil
import stat
import sys
import time
from pathlib import Path

import pytest

from mycodo.isolation import libraries, wire
from mycodo.isolation.libraries import LibraryError, environment_name, pin, requirement
from tests.isolation import clients
from tests.isolation.packages import source, wheel

linux = pytest.mark.skipif(sys.platform == "win32", reason="A process copies itself on Linux only")

DEVICE, OTHER = "0b2f7a4e-5c1d-4e8a-9f3b-2d6c8e1a7b90", "1c3f7a4e-5c1d-4e8a-9f3b-2d6c8e1a7b91"


# What's taken for a library


@pytest.mark.parametrize(
    ("given", "written"),
    [
        ("requests", "requests"),
        (" Adafruit_CircuitPython.BME280 ", "adafruit-circuitpython-bme280"),
        ("numpy >= 1.26, < 3", "numpy>=1.26,<3"),
        ("kasa[speedups, Extra_one]==0.7.*", "kasa[extra-one,speedups]==0.7.*"),
        ("a~=1.4.2", "a~=1.4.2"),
        ("pkg!=1.5,>1!2.0+local", "pkg!=1.5,>1!2.0+local"),
    ],
)
def test_a_library_with_the_versions_that_will_do(given, written):
    assert requirement(given) == written
    assert requirement(written) == written


@pytest.mark.parametrize(
    "given",
    [
        "",
        "-r /etc/passwd",
        "--index-url=http://elsewhere/simple",
        "requests --index-url http://elsewhere/simple",
        "mine @ https://elsewhere/mine.whl",
        "https://elsewhere/mine.whl",
        "git+https://elsewhere/mine",
        "./mine",
        "/home/someone/mine.whl",
        "requests; python_version < '3'",
        "requests\nmore",
        "requests>=",
        "requests>=1 <2",
        "requests[",
        "a" * 201,
        None,
        7,
    ],
)
def test_nothing_but_a_name_and_versions_is_a_library(given):
    with pytest.raises(LibraryError):
        requirement(given)


def test_one_exact_version():
    assert pin("Some_Library==1.2.3") == "some-library==1.2.3"
    assert pin(" a==1!2.0.post1+local.7 \n") == "a==1!2.0.post1+local.7"
    for given in ("a", "a>=1", "a==1.*", "a==1,<2", "a==1 --hash=sha256:00", "a @ file:///tmp/a", "-e a==1", None):
        with pytest.raises(LibraryError):
            pin(given)


def test_an_environments_name_can_be_a_folders():
    assert environment_name("shared-12") == "shared-12"
    for given in ("", "../devices", "a/b", "A", "a.ready", "-a", "a" * 49, None, 7):
        with pytest.raises(LibraryError):
            environment_name(given)


# The service, with a stand-in for uv


@pytest.fixture
def standin(tmp_path_factory):
    """The stand-in for uv, as a program."""
    return clients.standin(tmp_path_factory.mktemp("uv"))


@pytest.fixture
def service(begin, standin):
    return begin(uv=standin)


def built(service, name, *pins, **more):
    """Build an environment and seal it."""
    said = service.do("build", environment=name).ask(do="build", pins=list(pins), **more)
    assert said == {"built": True, "python": libraries.python_version()}, said
    service.do("seal", environment=name)
    return name


def where(tmp_path, name):
    return tmp_path / "environments" / name / "venv"


def until(is_so, seconds=10):
    ends = time.monotonic() + seconds
    while not is_so():
        assert time.monotonic() < ends, "It didn't come to be so"
        time.sleep(0.02)


def modes(folder):
    """The rights of everything in a folder, by its name from there."""
    found = {}
    for inside, folders, files in os.walk(folder):
        for name in (*folders, *files):
            path = Path(inside) / name
            if not path.is_symlink():
                found[str(path.relative_to(folder))] = stat.S_IMODE(path.stat().st_mode)
    return found


@linux
def test_an_environment_is_built_and_sealed_and_a_module_runs_with_it(service, tmp_path):
    name = built(service, "shared-1", "one==1.5", "has-a-program==1.0")
    assert service.do("about") == {
        "id": service.number,
        "python": libraries.python_version(),
        "uv": True,
        "environments": ["shared-1"],
    }
    # Nobody can write it any more, nothing in it would run as its owner, and nothing in it is closed
    folder = tmp_path / "environments" / name
    assert [one.name for one in folder.iterdir()] == ["venv"]
    found = modes(folder)
    assert found.pop("venv/bin/has-a-program") == 0o555
    assert found.pop("venv/pyvenv.cfg") == 0o444
    assert found.pop(f"venv/lib/python{libraries.python_version()}/site-packages/closed/inside.py") == 0o444
    assert found.pop(f"venv/lib/python{libraries.python_version()}/site-packages/one.py") == 0o444
    # Every folder can be gone through, and every other file read (one that puts Debian's libraries last
    # on the path is among them, where this is Debian's Python)
    assert all(mode == (0o555 if (folder / path).is_dir() else 0o444) for path, mode in found.items()), found
    assert stat.S_IMODE(folder.stat().st_mode) == 0o555

    module = service.start(DEVICE, environment=name)
    assert module.do("import one; said = one.VERSION") == "1.5"
    assert module.do("import sys; said = sys.executable") == str(where(tmp_path, name) / "bin/python")
    # And one without has none of them
    other = service.start(OTHER)
    assert "No module named 'one'" in other.do("try:\n import one\nexcept ImportError as error:\n said = str(error)")


@linux
def test_a_module_isnt_started_with_one_thats_built_and_not_sealed(service):
    assert service.do("build", environment="own-1").ask(do="build", pins=["one==1.0"])["built"]
    with pytest.raises(RuntimeError, match="There's no environment own-1 that's built"):
        service.start(DEVICE, environment="own-1")
    with pytest.raises(RuntimeError, match="There's no environment never that's built"):
        service.start(DEVICE, environment="never")
    with pytest.raises(RuntimeError, match="That isn't an environment's name"):
        service.start(DEVICE, environment="../devices")
    assert service.do("about")["environments"] == []
    service.do("seal", environment="own-1")
    assert service.start(DEVICE, environment="own-1").do("import one; said = one.VERSION") == "1.0"


@linux
def test_one_thats_built_is_never_changed(service):
    built(service, "shared-1", "one==1.0")
    with pytest.raises(RuntimeError, match="one that's built is never changed"):
        service.do("build", environment="shared-1")
    # And a second seal is the same as the first
    service.do("seal", environment="shared-1")
    with pytest.raises(RuntimeError, match="There's no environment shared-2 to make ready"):
        service.do("seal", environment="shared-2")


@linux
def test_a_build_that_failed_says_why_and_leaves_nothing_in_the_way(service, tmp_path):
    builder = service.do("build", environment="shared-1")
    said = builder.ask(do="build", pins=["one==1.0", "breaks==1.0"])
    # The beginning and the end of what uv said, however much that was
    assert said["failed"].startswith("error: Failed to build `breaks`") and said["failed"].endswith("the last line")
    assert "[...]" in said["failed"]
    assert len(said["failed"]) <= libraries.SAID_MOST
    assert "ended by itself" in service.why(builder)
    with pytest.raises(RuntimeError, match="There's no environment shared-1 that's built"):
        service.start(DEVICE, environment="shared-1")
    # The same name again: what the first left is removed before
    built(service, "shared-1", "two==2.0")
    assert sorted(one.name for one in libraries.site_packages(where(tmp_path, "shared-1")).glob("*.py")) == ["two.py"]


@linux
@pytest.mark.parametrize(
    "message",
    [
        {"do": "build", "pins": ["one==1.0", "--index-url=http://elsewhere"]},
        {"do": "build", "pins": ["one>=1.0"]},
        {"do": "build", "pins": "one==1.0"},
        {"do": "build", "pins": ["one==1.0"], "index": {"extra": ["--find-links=/tmp\n"]}},
        {"do": "resolve", "requirements": ["one @ file:///tmp/one"]},
        {"do": "run", "program": "sh"},
        {"pins": []},
    ],
)
def test_a_build_takes_nothing_but_libraries(service, message):
    said = service.do("build", environment="shared-1").ask(**message)
    assert list(said) == ["failed"], said


@linux
def test_one_that_a_module_runs_with_isnt_removed(service, tmp_path):
    built(service, "shared-1", "one==1.0")
    module = service.start(DEVICE, environment="shared-1")
    with pytest.raises(RuntimeError, match="A module still runs with the environment shared-1"):
        service.do("forget", environment="shared-1")
    assert module.do("import one; said = one.VERSION") == "1.0"
    service.do("end", copy=module.number)
    service.do("forget", environment="shared-1")
    assert not (tmp_path / "environments/shared-1").exists()
    assert service.do("about")["environments"] == []
    assert not any("shared-1" in key for key in json.loads((tmp_path / "ids.json").read_text()))
    with pytest.raises(RuntimeError, match="There's no environment shared-1 that's built"):
        service.start(DEVICE, environment="shared-1")
    # One that's gone already, and one that never was
    service.do("forget", environment="shared-1")
    service.do("forget", environment="never")


@linux
def test_a_build_thats_under_way_is_ended_when_its_environment_is_removed(service, tmp_path):
    builder = service.do("build", environment="own-1")
    builder.connection.sendall(wire.pack({"do": "build", "pins": ["sleeps==60"]}))
    with pytest.raises(RuntimeError, match="The environment own-1 is being built already"):
        service.do("build", environment="own-1")
    started = time.monotonic()
    service.do("forget", environment="own-1")
    assert time.monotonic() - started < 10
    assert not (tmp_path / "environments/own-1").exists()
    assert builder.is_gone()


@linux
def test_an_environment_has_a_user_id_of_its_own(service, tmp_path):
    first = service.start(DEVICE)
    built(service, "shared-1", "one==1.0")
    built(service, "own-1", "one==2.0")
    second = service.start(OTHER, environment="own-1")
    ids = json.loads((tmp_path / "ids.json").read_text())
    assert len(set(ids.values())) == 4
    assert {ids[DEVICE], ids[OTHER]} == {first.uid, second.uid}
    assert set(ids) == {DEVICE, OTHER, "environment/shared-1", "environment/own-1"}
    # And each has its own versions
    assert second.do("import one; said = one.VERSION") == "2.0"


@linux
def test_environments_the_daemon_doesnt_know_are_removed_and_devices_stay(begin, standin, tmp_path):
    service = begin(uv=standin)
    service.start(DEVICE)
    built(service, "shared-1", "one==1.0")
    built(service, "shared-2", "one==1.0")
    service.connection.close()
    service.process.wait(10)

    service = begin(uv=standin)
    assert service.do("about")["environments"] == ["shared-1", "shared-2"]
    # Without a word about environments, they stay
    service.do("only", keys=[DEVICE])
    assert service.do("about")["environments"] == ["shared-1", "shared-2"]
    service.do("only", keys=[DEVICE], environments=["shared-2"])
    assert service.do("about")["environments"] == ["shared-2"]
    until(lambda: list(json.loads((tmp_path / "ids.json").read_text())) == [DEVICE, "environment/shared-2"])
    assert not (tmp_path / "environments/shared-1").exists()
    assert service.start(DEVICE, environment="shared-2").do("import one; said = one.VERSION") == "1.0"


@linux
def test_one_for_another_python_isnt_used(service, tmp_path):
    built(service, "shared-1", "one==1.0")
    (tmp_path / "environments/shared-1.ready").write_text("2.7")
    with pytest.raises(RuntimeError, match=r"shared-1 is for Python 2\.7, and this is Python 3\."):
        service.start(DEVICE, environment="shared-1")
    assert service.do("about")["environments"] == []


@linux
def test_what_a_library_runs_when_its_found_is_in_the_modules_log(service):
    built(service, "shared-1", "with-pth==1.0")
    module = service.start(DEVICE, environment="shared-1")
    assert "found by a .pth file" in module.lines


@linux
def test_what_cant_be_let_stand_isnt_made_ready(service, tmp_path):
    for name, library, why in (
        ("own-1", "leaves-a-link", "a link that leads out of where they're installed"),
        ("own-2", "leaves-a-pipe", "something that's neither a file nor a folder"),
    ):
        said = service.do("build", environment=name).ask(do="build", pins=[f"{library}==1.0"])
        assert said["built"] is True
        with pytest.raises(RuntimeError, match=f"What was installed can't be used: one of the libraries left {why}"):
            service.do("seal", environment=name)
        with pytest.raises(RuntimeError, match=f"There's no environment {name} that's built"):
            service.start(DEVICE, environment=name)
        service.do("forget", environment=name)
    # A link that stays inside is one that a library can have, as the one to Python is
    said = service.do("build", environment="own-3").ask(do="build", pins=["one==1.0"])
    assert said["built"] is True
    packages = libraries.site_packages(where(tmp_path, "own-3"))
    (packages / "also_one.py").symlink_to("one.py")
    (packages / "upwards").symlink_to("../..")
    service.do("seal", environment="own-3")
    assert service.do("about")["environments"] == ["own-3"]
    # Removed here: what tidies up after the tests can't remove a link to a folder from one nobody can write
    service.do("forget", environment="own-3")
    until(lambda: not where(tmp_path, "own-3").parent.exists())


@linux
def test_what_another_environment_has_of_a_library_is_what_the_new_one_has(service, tmp_path):
    built(service, "shared-1", "one==1.5", "two==2.0")
    # Another version of it, or the library gone: that's what was asked for
    for name, pins in (("shared-2", ["one==1.7", "two==2.0", "three==1.0"]), ("shared-3", ["two==2.0"])):
        assert service.do("build", environment=name).ask(do="build", pins=pins)["built"] is True
        service.do("seal", environment=name, like="shared-1")
    # The same version, and another library wrote into its file
    said = service.do("build", environment="shared-4").ask(do="build", pins=["one==1.5", "overwrites==1.0"])
    assert said["built"] is True
    with pytest.raises(RuntimeError, match="a file of a library that other modules have already isn't what it was"):
        service.do("seal", environment="shared-4", like="shared-1")
    # Its file gone counts as well
    said = service.do("build", environment="shared-5").ask(do="build", pins=["one==1.5"])
    assert said["built"] is True
    (libraries.site_packages(where(tmp_path, "shared-5")) / "one.py").unlink()
    with pytest.raises(RuntimeError, match="isn't what it was"):
        service.do("seal", environment="shared-5", like="shared-1")
    # Two libraries that bring one file: whose is there goes by the order they were written in, which isn't
    # the same each time. Both as they were: the file is as it was.
    built(service, "shared-6", "twin-a==1.0", "twin-b==1.0")
    first = libraries.site_packages(where(tmp_path, "shared-6"))
    assert (first / "twins.py").read_text() == "FROM = 'twin-a', '1.0'\n"
    pins = ["three==1.0", "twin-a==1.0", "twin-b==1.0"]
    assert service.do("build", environment="shared-7").ask(do="build", pins=pins)["built"] is True
    second = libraries.site_packages(where(tmp_path, "shared-7"))
    assert (second / "twins.py").read_text() == "FROM = 'twin-b', '1.0'\n"
    (second / "__pycache__").mkdir()
    for name in ("twins.cpython-311.pyc", "three.cpython-311.pyc"):
        (second / "__pycache__" / name).write_bytes(b"compiled")
    service.do("seal", environment="shared-7", like="shared-6")
    assert (second / "twins.py").read_text() == "FROM = 'twin-a', '1.0'\n"
    # Compiled anew, where the others are: nobody can write there later
    mine = f"twins.{sys.implementation.cache_tag}.pyc"
    assert {one.name for one in (second / "__pycache__").iterdir()} == {"three.cpython-311.pyc", mine}
    assert (second / "__pycache__" / mine).read_bytes().startswith(importlib.util.MAGIC_NUMBER)
    found = modes(second)
    assert found["twins.py"] == 0o444 and found["__pycache__"] == 0o555 and found[f"__pycache__/{mine}"] == 0o444
    assert modes(second.parent)["site-packages"] == 0o555
    assert not [name for name in found if "as-before" in name]
    # One of them in another version: the file that the other still has is another one, as for any library
    pins = ["twin-a==1.0", "twin-b==2.0"]
    assert service.do("build", environment="shared-9").ask(do="build", pins=pins)["built"] is True
    with pytest.raises(RuntimeError, match="isn't what it was"):
        service.do("seal", environment="shared-9", like="shared-6")
    # Compared with one that's ready, and nothing else
    with pytest.raises(RuntimeError, match="There's no environment shared-4 that's built"):
        service.do("seal", environment="shared-5", like="shared-4")
    with pytest.raises(RuntimeError, match="isn't an environment's name"):
        service.do("seal", environment="shared-5", like="../shared-1")
    assert service.do("about")["environments"] == ["shared-1", "shared-2", "shared-3", "shared-6", "shared-7"]


def test_the_systems_versions(tmp_path):
    folder = tmp_path / "dist-packages"
    folder.mkdir()

    def library(name, version, *needs):
        about = folder / f"{name}-{version}.dist-info"
        about.mkdir()
        requires = "".join(f"Requires-Dist: {one}\n" for one in needs)
        (about / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n{requires}")

    for name, version in (("Some_Lib", "1.24.2"), ("other", "2.0"), ("twice", "1.0"), ("Twice", "2.0")):
        library(name, version)
    (folder / "broken-1.0.dist-info").mkdir()
    library("odd", "not a version")
    # What a library says it needs: not what's only for an extra, and not what the system doesn't have
    library("camera", "3.0", "Some_Lib >=1.2", "helper", "other ; extra == 'gui'", "not-there")
    library("helper", "3.0", "deeper (>=1)", "camera")
    for name in ("deeper", "plots", "numbers", "dates", "unrelated"):
        library(name, "3.0")
    # What the system says: the files of a package, and the packages it needs
    info, status = tmp_path / "info", tmp_path / "status"
    info.mkdir()
    (info / "python3-picam.list").write_text(f"/usr/bin/picam\n{folder}/camera-3.0.dist-info\n{folder}/camera\n")
    (info / "python3-lib:arm64.list").write_text(f"{folder}/Some_Lib-1.24.2.egg-info\n/elsewhere/other-2.0.egg-info\n")
    (info / "python3-matplot.list").write_text(f"{folder}/plots-3.0.egg-info/PKG-INFO\n{folder}/plots-3.0.egg-info\n")
    status.write_text(
        "Package: python3-matplot\nStatus: install ok installed\n"
        "Depends: libc6 (>= 2.34), python3-numbers (>= 1:1.22.0), python3-numbers-abi9, python3:any, "
        "python3-dates | python3-ghost, python3 (<< 3.12)\nDescription: plots\n more of it\n\n"
        "Package: python3-numbers\nPre-Depends: python3-lib:any\n\n"
        "Package: something-else\nDepends: python3-unrelated\n"
    )
    every = [
        "camera==3.0", "dates==3.0", "deeper==3.0", "helper==3.0", "numbers==3.0", "other==2.0", "plots==3.0",
        "some-lib==1.24.2", "unrelated==3.0",
    ]  # fmt: skip
    for packages, expected in (
        (["python3-picam"], ["camera==3.0", "deeper==3.0", "helper==3.0", "some-lib==1.24.2"]),
        (["python3-lib"], ["some-lib==1.24.2"]),
        # What the system says it needs, where the library itself doesn't, and what those need
        (["python3-matplot"], ["dates==3.0", "numbers==3.0", "plots==3.0", "some-lib==1.24.2"]),
        # By its name, where the system doesn't list its files
        (["python3-other"], ["other==2.0"]),
        (["python3-some.lib", "python3-deeper"], ["deeper==3.0", "some-lib==1.24.2"]),
        # Not known what it is: each written the one way, and nothing that isn't one version of one library
        (["python3-unknown"], every),
        (["python3-lib", "python3-twice"], every),
        ([], []),
    ):
        assert libraries.system_pins(folder, packages, info, status) == expected, packages
    # Without what the system says, what the libraries say is all there is
    assert libraries.system_pins(folder, ["python3-matplot"], info, tmp_path / "none") == ["plots==3.0"]
    assert libraries.system_pins(tmp_path / "nothing", ["python3-lib"], info, status) == []
    assert libraries.system_pins(None, ["python3-lib"], info, status) == []
    with pytest.raises(libraries.LibraryError, match="isn't the name of a package"):
        libraries.system_pins(folder, ["../../etc/passwd"], info, status)


def test_how_uv_reaches_the_network():
    assert libraries._network({}) == {}
    told = libraries._network({"proxy": "http://user:word@192.0.2.2:3128", "system_certificates": True})
    assert told["HTTPS_PROXY"] == told["https_proxy"] == told["ALL_PROXY"] == "http://user:word@192.0.2.2:3128"
    assert told["UV_SYSTEM_CERTS"] == "1"
    for wrong in ("192.0.2.2:3128", "file:///etc/passwd", "http://a b", 7):
        with pytest.raises(libraries.LibraryError) as raised:
            libraries._network({"proxy": wrong})
        # It can have a password in it
        assert str(wrong) not in str(raised.value)


@linux
def test_the_systems_versions_are_kept_for_a_module_that_uses_the_systems(service, tmp_path, monkeypatch):
    finder = service.do("start", key=None, libraries=True)
    said = finder.ask(do="resolve", requirements=["one"], constraints=[], system=["python3-one"])
    assert said == {"pins": ["one==1.0"]}
    for wrong in (True, "python3-one", ["../x"]):
        finder = service.do("start", key=None, libraries=True)
        assert "failed" in finder.ask(do="resolve", requirements=["one"], constraints=[], system=wrong)


@linux
def test_versions_are_found_by_a_copy_that_does_nothing_else(service):
    finder = service.do("start", key=None, libraries=True)
    said = finder.ask(do="resolve", requirements=["One>=1", "two==2.5", "three"], constraints=["one==1.7", "four==4.0"])
    assert said == {"pins": ["one==1.7", "three==1.0", "two==2.5"]}
    assert "ended by itself" in service.why(finder)
    # It builds nothing
    finder = service.do("start", key=None, libraries=True)
    assert "doesn't do 'build'" in finder.ask(do="build", pins=["one==1.0"])["failed"]
    # And what doesn't fit is said as uv says it
    finder = service.do("start", key=None, libraries=True)
    said = finder.ask(do="resolve", requirements=["nothing-fits"], constraints=[])
    assert "nothing-fits has no version that fits" in said["failed"]
    finder = service.do("start", key=None, libraries=True)
    assert finder.ask(do="resolve", requirements=[], constraints=["one==1.0"]) == {"pins": []}


@linux
def test_without_uv_it_says_so(begin):
    service = begin()
    assert service.do("about")["uv"] is False
    said = service.do("build", environment="shared-1").ask(do="build", pins=["one==1.0"])
    assert "uv, which installs libraries, isn't there" in said["failed"]


@linux
def test_libraries_arent_installed_on_a_disk_thats_nearly_full(begin, standin, tmp_path):
    service = begin(uv=standin, every=0.1, keep_free=10**9)
    device = service.start(DEVICE)
    builder = service.do("build", environment="shared-1")
    builder.connection.sendall(wire.pack({"do": "build", "pins": ["sleeps==60"]}))
    time.sleep(0.5)
    # What a test says is written to the disk, by nobody the service sees
    (tmp_path / "written-unseen").write_text(str(10**12 - 10**8))
    why = service.why(builder)
    assert "The disk is nearly full" in why
    assert "so libraries aren't installed now" in why
    # The module that wrote nothing goes on
    assert device.do("said = 1") == "1"


@linux
def test_a_folder_thats_reached_by_a_link_is_compared_all_the_same(begin, standin, tmp_path, tmp_path_factory):
    # /var/lib on another disk, say: the service's folder is a link to where it is
    link = tmp_path_factory.mktemp("links") / "state"
    link.symlink_to(tmp_path, target_is_directory=True)
    service = begin(uv=standin, folder=link)
    built(service, "shared-1", "one==1.5")
    said = service.do("build", environment="shared-2").ask(do="build", pins=["one==1.5", "overwrites==1.0"])
    assert said["built"] is True
    with pytest.raises(RuntimeError, match="isn't what it was"):
        service.do("seal", environment="shared-2", like="shared-1")
    # And a file that two libraries bring is taken from the one before
    built(service, "shared-4", "twin-a==1.0", "twin-b==1.0")
    pins = ["twin-a==1.0", "twin-b==1.0"]
    assert service.do("build", environment="shared-5").ask(do="build", pins=pins)["built"] is True
    file = libraries.site_packages(where(tmp_path, "shared-5")) / "twins.py"
    assert file.read_text() == "FROM = 'twin-b', '1.0'\n"
    service.do("seal", environment="shared-5", like="shared-4")
    assert file.read_text() == "FROM = 'twin-a', '1.0'\n"


# With uv itself

UV = os.environ.get("MYCODO_TEST_UV_PROGRAM") or shutil.which("uv")
with_uv = pytest.mark.skipif(sys.platform == "win32" or UV is None, reason="uv isn't here, or this isn't Linux")


@pytest.fixture
def index(tmp_path_factory):
    """Where uv finds libraries in these tests: a folder, and nowhere else."""
    folder = tmp_path_factory.mktemp("index")
    wheel(folder, "sensor-driver", "1.0", "bus-library>=1,<2")
    wheel(folder, "sensor-driver", "2.0", "bus-library>=2")
    wheel(folder, "bus-library", "1.4")
    wheel(folder, "bus-library", "1.5")
    wheel(folder, "bus-library", "2.1")
    wheel(folder, "other-driver", "3.0", "bus-library>=1.5")
    source(folder, "built-here", "1.0", ["os.getcwd()", "open('/nowhere/at/all')"])
    # Two that bring one file, as some libraries on PyPI do
    for name in ("twin-a", "twin-b"):
        wheel(folder, name, "1.0", also={"twins/__init__.py": f"FROM = {name!r}\n"})
    return {"find_links": [str(folder)], "only_these": True}


RUNS_PYTHON = """
import sys
asks = "import sensor_driver, sys; print(sensor_driver.VERSION, sys.prefix); import pydantic"
done = subprocess.run([sys.executable, "-c", asks], capture_output=True, text=True)
said = done.stdout + done.stderr
"""


def found(service, needed, kept=(), **more):
    return service.do("start", key=None, libraries=True).ask(
        do="resolve", requirements=list(needed), constraints=list(kept), **more
    )


@with_uv
def test_uv_finds_versions_that_fit_and_keeps_those_there_are(begin, index):
    service = begin(uv=UV)
    assert found(service, ["sensor-driver"], index=index) == {"pins": ["bus-library==2.1", "sensor-driver==2.0"]}
    assert found(service, ["sensor-driver<2"], index=index) == {"pins": ["bus-library==1.5", "sensor-driver==1.0"]}
    # A version that's there already stays, where a newer one would do too
    said = found(service, ["sensor-driver<2", "other-driver"], ["bus-library==1.5"], index=index)
    assert said == {"pins": ["bus-library==1.5", "other-driver==3.0", "sensor-driver==1.0"]}
    said = found(service, ["sensor-driver<2"], ["bus-library==1.4"], index=index)
    assert said == {"pins": ["bus-library==1.4", "sensor-driver==1.0"]}
    # And what can't be had together is said, with what it is
    said = found(service, ["sensor-driver>=2"], ["bus-library==1.5"], index=index)
    assert "bus-library" in said["failed"]
    assert "sensor-driver" in said["failed"]
    assert "pins" not in said
    said = found(service, ["a-library-nobody-has"], index=index)
    assert "a-library-nobody-has" in said["failed"]


@with_uv
def test_uv_builds_an_environment_a_module_runs_with(begin, index, tmp_path):
    service = begin(uv=UV)
    name = built(service, "shared-1", "bus-library==1.5", "sensor-driver==1.0", index=index)
    venv = where(tmp_path, name)
    packages = libraries.site_packages(venv)
    assert (packages / "sensor_driver.py").read_text() == "VERSION = '1.0'\n"
    # Compiled when it was built: nobody can write there now
    assert list((packages / "__pycache__").glob("sensor_driver.*.pyc"))
    assert not os.access(packages, os.W_OK) or os.geteuid() == 0
    assert [one.name for one in (tmp_path / "environments" / name).iterdir()] == ["venv"]

    module = service.start(DEVICE, environment=name)
    assert module.do("import bus_library, sensor_driver; said = bus_library.VERSION") == "1.5"
    # A Python it starts itself has them too, and nothing of Mycodo's
    ran = module.do(RUNS_PYTHON)
    assert ran.splitlines()[0] == f"1.0 {venv}"
    assert "No module named 'pydantic'" in ran


@with_uv
def test_a_file_that_two_libraries_bring_is_as_it_was_whichever_uv_wrote_last(begin, index, tmp_path):
    service = begin(uv=UV)
    pins = ["bus-library==1.5", "twin-a==1.0", "twin-b==1.0"]
    first = libraries.site_packages(where(tmp_path, built(service, "shared-1", *pins, index=index)))
    was = (first / "twins/__init__.py").read_text()
    assert was in ("FROM = 'twin-a'\n", "FROM = 'twin-b'\n")
    # uv installs several at once: which one's file is there isn't the same each time
    for number in range(2, 6):
        name = f"shared-{number}"
        said = service.do("build", environment=name).ask(do="build", pins=[*pins, "other-driver==3.0"], index=index)
        assert said["built"] is True
        service.do("seal", environment=name, like="shared-1")
        assert (libraries.site_packages(where(tmp_path, name)) / "twins/__init__.py").read_text() == was
    module = service.start(DEVICE, environment="shared-5")
    assert module.do("import twins, other_driver; said = twins.FROM") == was.split("'")[1]


@with_uv
def test_uv_says_why_an_environment_cant_be_built(begin, index):
    service = begin(uv=UV)
    said = service.do("build", environment="own-1").ask(do="build", pins=["sensor-driver==9.9"], index=index)
    assert "sensor-driver" in said["failed"]
    with pytest.raises(RuntimeError, match="There's no environment own-1 that's built"):
        service.start(DEVICE, environment="own-1")


@with_uv
def test_uv_builds_a_library_from_its_source_with_the_librarys_own_code(begin, index, tmp_path):
    service = begin(uv=UV)
    assert found(service, ["built-here"], index=index) == {"pins": ["built-here==1.0"]}
    name = built(service, "own-1", "built-here==1.0", index=index)
    module = service.start(DEVICE, environment=name)
    assert module.do("import built_here; said = built_here.TRIED") == str(
        {"os.getcwd()": "done", "open('/nowhere/at/all')": "FileNotFoundError"}
    )
    # What it was built with is gone, and only what was built is there
    assert [one.name for one in (tmp_path / "environments" / name).iterdir()] == ["venv"]
