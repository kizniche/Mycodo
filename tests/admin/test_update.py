"""Updating Mycodo: what's asked of GitHub, the update itself, its service, and the command."""

import asyncio
import contextlib
import io
import json
import socket
import tarfile
import threading
import time

import pytest

from mycodo.admin import install, switch, update
from mycodo.admin.github import RUNS, Beyond, Commit, GitHub, GitHubError
from mycodo.admin.system import NOTE, AdminError, Result
from mycodo.admin.update import Service, Updates
from tests.admin.conftest import COMMIT, linux
from tests.admin.played_github import MIGRATION, Made, PlayedGitHub
from tests.admin.test_install import current, quiet, releases

SOURCE = {"pyproject.toml": b"", "uv.lock": b"", "mycodo/__init__.py": b"# the next one\n"}
NEXT, LATER, OLDER = "a" * 40, "b" * 40, "c" * 40


def merged(number, title):
    return f"Merge pull request #{number} from someone/a-branch\n\n{title}"


@pytest.fixture
def github():
    """The commit that runs, one that's newer and passed its tests, and one whose tests didn't pass."""
    commits = [
        Made(OLDER, "2026-12-28T10:00:00Z"),
        Made(COMMIT, "2026-12-29T20:14:12Z"),
        Made("1" * 40, "2026-12-29T21:00:00Z", "Part of a branch", passed=False),
        Made("2" * 40, "2026-12-29T21:30:00Z", merged(1766, "Mycodo 9: the first"), files=("docs/index.md",)),
        Made("3" * 40, "2026-12-29T21:40:00Z", "The second (#1767)\n\nMore about it"),
        Made(NEXT, "2026-12-29T22:00:00Z", merged(1768, "Mycodo 9: the <third>"), files=(MIGRATION,)),
        Made(LATER, "2026-12-29T23:00:00Z", merged(1769, "Its tests still run"), passed=False),
    ]
    with PlayedGitHub(commits, dict(SOURCE)) as played:
        yield played


def test_the_newest_version_that_passed_and_what_is_new_in_it(github):
    asked = GitHub(github.url)
    # The one after it is told of too, since its tests aren't done
    running = Beyond(LATER, 1769, "Its tests still run", "running")
    assert asked.newest() == (Commit(NEXT, "2026-12-29T22:00:00Z"), (running,))
    new = asked.difference(COMMIT, NEXT)
    # The pull requests, the newest first. What's in their branches isn't said.
    assert new.titles == ((1768, "Mycodo 9: the <third>"), (1767, "The second"), (1766, "Mycodo 9: the first"))
    assert (new.status, new.commits, new.settings) == ("ahead", 4, "yes")
    assert asked.difference(COMMIT, "3" * 40).settings == "no"
    assert asked.difference(NEXT, NEXT).status == "identical"
    assert asked.difference(NEXT, COMMIT).status == "behind"
    # Not a commit of GitHub's, or not known
    assert asked.difference("9" * 40, NEXT).status == "unknown" and asked.difference(None, NEXT).status == "unknown"
    # One commit: only when it passed. Anything that isn't a commit's name isn't even asked about.
    assert asked.passed(NEXT) == Commit(NEXT, "2026-12-29T22:00:00Z") and asked.passed(LATER) is None
    before = len(github.asked)
    for name in ("master", "", NEXT[:9], NEXT + "&branch=x", NEXT.upper(), f"{NEXT}\n"):
        assert asked.passed(name) is None
    assert len(github.asked) == before
    github.commits.clear()
    assert asked.newest() == (None, ())


def test_what_is_newer_and_why_it_is_not_offered(github):
    ended = [("failure", "failed"), ("timed_out", "failed"), ("cancelled", "stopped"), (None, "running")]
    for number, (conclusion, _) in enumerate(ended):
        run = {"status": "completed" if conclusion else "queued", "conclusion": conclusion}
        github.commits.append(Made(f"{number:040x}", "2026-12-30T00:00:00Z", f"Change {number}\n\nMore", False, run))
    newest, beyond = GitHub(github.url).newest()
    assert newest.name == NEXT and [one.why for one in beyond] == ["running", "stopped", "failed", "failed", "running"]
    assert beyond[0] == Beyond(f"{3:040x}", None, "Change 3", "running")
    # One that passed has those before it in it, whatever became of their own tests
    github.commits.append(Made("d" * 40, "2026-12-30T01:00:00Z"))
    assert GitHub(github.url).newest() == (Commit("d" * 40, "2026-12-30T01:00:00Z"), ())
    # More of them than are looked at: the last that passed is found all the same
    github.commits += [Made(f"{number:040x}", "2026-12-30T02:00:00Z", passed=False) for number in range(100, 130)]
    newest, beyond = GitHub(github.url).newest()
    assert newest.name == "d" * 40 and len(beyond) == RUNS
    # One of them passed between the two questions: only those after it aren't in it
    asked = GitHub(github.url)
    asked._passed = lambda which: Commit(beyond[3].name, "2026-12-30T01:00:00Z")
    assert asked.newest() == (Commit(beyond[3].name, "2026-12-30T01:00:00Z"), beyond[:3])


@pytest.mark.parametrize(
    ("changed", "settings"),
    [
        ({"filename": "mycodo/builtin/inputs/one.py", "patch": "@@ -1 +1 @@\n-    a = 1\n+    a = 2"}, "no"),
        ({"filename": "mycodo/builtin/inputs/one.py", "patch": "@@ -1 +1,2 @@\n a\n+    options_version = 2"}, "maybe"),
        # Beside the change, not in it
        ({"filename": "mycodo/builtin/inputs/one.py", "patch": "@@ -1,2 +1,2 @@\n     options_version = 2\n+a"}, "no"),
        # Too large a change for GitHub to show, only another name, and one nobody has yet
        ({"filename": "mycodo/builtin/inputs/one.py"}, "maybe"),
        ({"filename": "mycodo/builtin/inputs/one.py", "status": "renamed", "changes": 0}, "no"),
        ({"filename": "mycodo/builtin/inputs/new.py", "status": "added", "patch": "+    options_version = 2"}, "no"),
        ({"filename": "docs/modules.md", "patch": "+options_version"}, "no"),
    ],
)
def test_a_module_that_keeps_its_options_another_way(github, changed, settings):
    github.commits[-1] = Made(LATER, "2026-12-29T23:00:00Z", files=({"status": "modified", "changes": 2} | changed,))
    assert GitHub(github.url).difference(NEXT, LATER).settings == settings


def test_more_than_a_page_of_changes(github):
    many = [Made(f"{number:040x}", "2026-12-30T00:00:00Z", f"Change (#{number})") for number in range(2000, 2650)]
    github.commits += many
    new = GitHub(github.url).difference(COMMIT, many[-1].name)
    # GitHub gives the oldest first. The newest are the ones to tell.
    assert new.commits == 655 and new.cut
    assert [number for number, _ in new.titles] == list(range(2649, 2194, -1))
    few = GitHub(github.url).difference(COMMIT, many[200].name)
    assert few.commits == 206 and not few.cut and few.titles[0][0] == 2200 and len(few.titles) == 205
    # The list of files ends at 300: there may be one that changes the settings after them
    github.commits = [Made(COMMIT, "2026-12-29T20:14:12Z"), *many]
    assert GitHub(github.url).difference(COMMIT, many[-1].name).settings == "maybe"


@pytest.mark.parametrize(
    "run",
    [
        {"head_branch": "8.x"},
        {"event": "pull_request"},
        {"conclusion": "failure"},
        {"head_repository": {"full_name": "someone/Mycodo"}},
        {"head_repository": None},
        {"head_sha": "not a commit"},
        {"head_commit": {"timestamp": "yesterday"}},
    ],
)
def test_a_run_that_isnt_masters_or_didnt_pass_isnt_a_version(github, run):
    github.run = run
    assert GitHub(github.url).newest()[0] is None and GitHub(github.url).passed(NEXT) is None


@pytest.mark.parametrize(
    ("instead", "said"),
    [
        (403, "asked too often from this network"),
        (429, "asked too often from this network"),
        (500, "answered with an error \\(500\\)"),
        # To another address: never followed
        (302, "answered with an error \\(302\\)"),
        ("half", "broke off|can't be read"),
    ],
)
def test_github_not_answering_as_it_should(github, instead, said):
    github.instead = instead
    with pytest.raises(GitHubError, match=said):
        GitHub(github.url).newest()
    assert not any("elsewhere" in one for one in github.asked)


def test_github_that_cant_be_reached(tmp_path):
    with PlayedGitHub() as gone:
        pass
    with pytest.raises(GitHubError, match="GitHub can't be reached"):
        GitHub(gone.url).newest()


def test_a_source_is_unpacked_into_its_folder(github, tmp_path):
    github.source = {**SOURCE, "mycodo/web/static/app.css": b"x" * 70000}
    to = tmp_path / "source"
    GitHub(github.url).download(Commit(NEXT, ""), to)
    assert sorted(file.relative_to(to).as_posix() for file in to.rglob("*") if file.is_file()) == sorted(github.source)
    assert (to / "mycodo/web/static/app.css").read_bytes() == b"x" * 70000


def entry(name, kind=tarfile.REGTYPE, link=""):
    made = tarfile.TarInfo(name)
    made.type, made.linkname = kind, link
    return made


@pytest.mark.parametrize(
    "extra",
    [
        entry(f"Mycodo-{NEXT}/../outside"),
        entry("/outside"),
        entry("another/file"),
        entry(f"Mycodo-{NEXT}/link", tarfile.SYMTYPE, "/etc/passwd"),
        entry(f"Mycodo-{NEXT}/link", tarfile.LNKTYPE, "../../etc/passwd"),
        entry(f"Mycodo-{NEXT}/pipe", tarfile.FIFOTYPE),
        # The same file twice
        entry(f"Mycodo-{NEXT}/uv.lock"),
    ],
)
def test_a_source_with_something_else_in_it_is_refused(github, tmp_path, extra):
    github.extra = (extra,)
    with pytest.raises(GitHubError, match="can't be unpacked"):
        GitHub(github.url).download(Commit(NEXT, ""), tmp_path / "source")
    assert not (tmp_path / "outside").exists()


def test_a_source_of_another_commit_or_half_of_one_is_refused(github, tmp_path, monkeypatch):
    asked = GitHub(github.url)
    github.comment = LATER
    with pytest.raises(GitHubError, match="it's of another commit"):
        asked.download(Commit(NEXT, ""), tmp_path / "one")
    github.comment, github.instead, github.where = None, "half", "tar.gz"
    with pytest.raises(GitHubError, match="broke off"):
        asked.download(Commit(NEXT, ""), tmp_path / "two")
    github.instead = None
    monkeypatch.setattr("mycodo.admin.github.SOURCE_MOST", 1000)
    github.source = {**SOURCE, "large": b"0" * 100000}
    with pytest.raises(GitHubError, match="far larger than it should be"):
        asked.download(Commit(NEXT, ""), tmp_path / "three")


def test_mycodos_source_has_no_links():
    """An update unpacks files and folders only: a link in the repository would stop every update."""
    import subprocess
    from pathlib import Path

    here = Path(__file__).parents[2]
    if not (here / ".git").exists():
        pytest.skip("Not a checkout")
    listed = subprocess.run(["git", "-C", here, "ls-files", "-s"], capture_output=True, text=True, check=True).stdout
    assert listed and not [line for line in listed.splitlines() if line.startswith("120000")]


# The update


@pytest.fixture
def installed(system, ready, github, monkeypatch):
    """A Mycodo that runs, and an update that installs the source GitHub gives out."""
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), quiet)

    def follow(command, folder, line):
        assert command[:5] == ["/usr/bin/python3", "-B", "-m", "mycodo.admin", "install"]
        assert command[5:8] == ["--from-source", ".", "--steps"] and command[-1] == "--no-influxdb"
        uv = command[command.index("--uv") + 1]
        # The one in the release that runs: nothing of anybody's home
        assert uv == str(system.path(f"/opt/mycodo/releases/{current(system)}/uv"))
        given = install.Options(
            source=folder, uv=uv, no_influxdb=True, step=lambda name: line(f"{update.STEP_MARK}{name}")
        )
        try:
            install.install(system, given, line)
        except AdminError as error:
            return 1, f"mycodo-admin: {error}\n"
        return 0, ""

    monkeypatch.setattr(system, "follow", follow)
    monkeypatch.setattr(
        update, "ask_daemon", lambda path, what: {"one": {"state": "running"}, "two": {"state": "error"}}
    )
    system.answers["git -C"] = Result(128, "", "not a git repository")
    return Updates(system, GitHub(github.url), quiet)


def written(system, name="progress.json"):
    return json.loads(system.path(f"/var/lib/mycodo-update/{name}").read_text(encoding="utf-8"))


@linux
def test_looking_for_a_newer_version(system, installed, github):
    found = installed.look()
    assert found["state"] == "update" and found["commit"] == NEXT and found["committed"] == "2026-12-29T22:00:00Z"
    assert found["titles"][0] == [1768, "Mycodo 9: the <third>"] and found["settings"] == "yes" and found["compared"]
    assert found["beyond"] == [[LATER, 1769, "Its tests still run", "running"]] and not found["beyond_more"]
    folder = system.path("/var/lib/mycodo-update")
    assert update.looked(folder, COMMIT) == found
    # It's about the version that ran then: not about another one
    assert update.looked(folder, NEXT) is None
    assert system.owned["var/lib/mycodo-update"] == ("root", "mycodo", 0o750)
    # Asked again right away, it says the same without asking GitHub
    asked = len(github.asked)
    assert installed.look() == found and len(github.asked) == asked
    # GitHub that doesn't answer doesn't take what was found before
    file = folder / "looked.json"
    file.write_text(json.dumps(found | {"at": "2026-12-29T00:00:00+00:00"}), encoding="utf-8")
    github.instead = 500
    again = installed.look()
    assert again["error"].startswith("GitHub answered with an error") and again["commit"] == NEXT
    assert again["at"] == "2026-12-29T00:00:00+00:00" and again["tried"]
    github.instead = None
    assert "error" not in installed.look()


@linux
def test_a_version_that_runs_and_isnt_masters(system, installed, github):
    """Somebody's own: by the dates, and it's said that what's new can't be told."""
    file = system.path(f"/opt/mycodo/releases/{current(system)}/release.json")
    about = json.loads(file.read_text(encoding="utf-8"))
    file.write_text(json.dumps(about | {"commit": "9" * 40}), encoding="utf-8")
    found = installed.look()
    assert found["state"] == "update" and not found["compared"] and found["settings"] == "maybe"
    file.write_text(
        json.dumps(about | {"commit": "9" * 40, "committed": "2026-12-30T00:00:00+01:00"}), encoding="utf-8"
    )
    system.path("/var/lib/mycodo-update/looked.json").unlink()
    assert installed.look()["state"] == "current"
    # The newest that passed is the one that runs, or older than it
    file.write_text(json.dumps(about | {"commit": LATER}), encoding="utf-8")
    found = installed.look()
    assert found["state"] == "current" and found["beyond"] == []
    # What's newer than one that runs without having passed: only what came after it
    system.path("/var/lib/mycodo-update/looked.json").unlink()
    github.commits.append(Made("d" * 40, "2026-12-30T00:00:00Z", "After it", passed=False))
    found = installed.look()
    assert found["state"] == "current" and found["beyond"] == [["d" * 40, None, "After it", "running"]]


@linux
def test_an_update_from_one_release_to_the_next_and_back(system, installed):
    first = current(system)
    how = installed.update(NEXT)
    second = current(system)
    assert how["state"] == "done" and second != first and second.endswith(NEXT[:9]) and system.runs
    assert how == written(system)
    assert how["from"]["commit"] == COMMIT and how["to"] == {"commit": NEXT, "committed": "2026-12-29T22:00:00Z"}
    # To tell afterwards which of them don't run any more
    assert how["ran"] == ["one"] and how["step"] == "starting" and "remark" not in how
    assert any(line.startswith("Building release") for line in how["log"])
    about = json.loads(system.path(f"/opt/mycodo/releases/{second}/release.json").read_text(encoding="utf-8"))
    assert about["commit"] == NEXT and about["committed"] == "2026-12-29T22:00:00Z" and about["installed"]
    # What was fetched isn't left behind
    assert not system.path("/opt/mycodo/update").exists()

    how = installed.back()
    assert how["state"] == "done" and how["kind"] == "back" and current(system) == first and system.runs
    assert how["to"]["commit"] == COMMIT
    how = installed.back()
    assert how["state"] == "failed" and "no version to go back to" in how["reason"] and not how["went_back"]
    assert system.runs


@linux
@pytest.mark.parametrize("wanted", [LATER, OLDER, COMMIT, "9" * 40])
def test_a_commit_that_isnt_newer_or_didnt_pass_is_refused(system, installed, wanted):
    first = current(system)
    how = installed.update(wanted)
    assert how["state"] == "failed" and not how["went_back"] and releases(system) == [first] and system.runs
    assert "passed its tests" in how["reason"] or "isn't newer" in how["reason"]


@linux
@pytest.mark.parametrize(
    ("where", "instead", "reason"),
    [
        ("actions", 500, "GitHub answered with an error"),
        ("compare", 500, "GitHub answered with an error"),
        ("tar.gz", 500, "GitHub answered with an error"),
        ("tar.gz", "half", "GitHub's answer broke off"),
    ],
)
def test_github_failing_in_the_middle_changes_nothing(system, installed, github, where, instead, reason):
    first = current(system)
    github.instead, github.where = instead, where
    how = installed.update(NEXT)
    assert how["state"] == "failed" and reason in how["reason"] and not how["went_back"] and how["step"] == "getting"
    assert releases(system) == [first] and system.runs and not system.path("/opt/mycodo/update").exists()


@linux
def test_no_space_is_said_before_anything_is_fetched(system, installed, github, monkeypatch):
    monkeypatch.setattr(system, "free_space", lambda path: 100 * 2**20)
    how = installed.update(NEXT)
    assert "A release needs about 300 MB" in how["reason"] and not github.asked
    # Enough for a release, and not for a copy of the settings
    database = system.path("/var/lib/mycodo/mycodo.db")
    database.parent.mkdir(parents=True)
    with database.open("wb") as opened:
        opened.truncate(400 * 2**20)
    monkeypatch.setattr(system, "free_space", lambda path: 500 * 2**20)
    how = installed.update(NEXT)
    assert "The settings are copied before they're changed, which needs about 850 MB" in how["reason"]
    assert not github.asked and system.runs


@linux
def test_a_program_that_a_new_version_needs(system, installed, ready, monkeypatch):
    monkeypatch.setattr(install, "NEEDED_PROGRAMS", {"nginx": "nginx", "something": "libsomething", "more": "abc"})
    with pytest.raises(AdminError, match="needs something and more.*sudo apt install abc libsomething"):
        install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), quiet)
    assert len(releases(system)) == 1 and system.runs


@linux
def test_a_version_that_doesnt_start(system, installed, monkeypatch):
    first = current(system)
    monkeypatch.setattr(switch, "HEALTH_TIMEOUT", 0.2)
    answers = switch.daemon_status
    monkeypatch.setattr(switch, "daemon_status", lambda socket: None)
    system.answers["journalctl -u mycodo-daemon.service"] = Result(0, "ERROR It can't\n", "")
    how = installed.update(NEXT)
    assert how["state"] == "failed" and how["went_back"] and how["step"] == "starting"
    # The reason, with the last lines of its log
    assert how["reason"].startswith("The daemon didn't answer") and how["reason"].endswith("ERROR It can't")
    assert current(system) == first and system.runs
    # A build that fails changes nothing
    monkeypatch.setattr(switch, "daemon_status", answers)
    system.answers[f"{system.path('/opt/mycodo/releases')}/{first}/uv sync"] = Result(1, "", "error: no such package")
    how = installed.update(NEXT)
    assert how["state"] == "failed" and not how["went_back"] and how["step"] == "building"
    assert "no such package" in how["reason"] and releases(system) == [first] and system.runs


@linux
def test_a_version_that_runs_and_isnt_served(system, installed, monkeypatch):
    """The new one runs: what's wrong is said, and isn't an update that failed."""
    monkeypatch.setattr("mycodo.admin.web.SITE_TIMEOUT", 0.1)
    monkeypatch.setattr(system, "web_answers", lambda port, timeout=5.0: False)
    first = current(system)
    how = installed.update(NEXT)
    assert how["state"] == "done" and current(system) != first and "Its web interface isn't served" in how["remark"]


@linux
def test_an_installer_that_was_killed(system, installed, monkeypatch):
    """It couldn't put things back itself: the update does."""
    first = current(system)
    follow, undo = system.follow, switch.undo

    class Killed(BaseException):
        pass

    def dies(*arguments, **more):
        raise Killed

    def killed(command, folder, line):
        with monkeypatch.context() as patched:
            patched.setattr(switch, "undo", dies)
            patched.setattr(switch, "_start", dies)
            with pytest.raises(Killed):
                follow(command, folder, line)
        assert not system.runs and system.path(NOTE).exists() and switch.undo is undo
        return -9, ""

    monkeypatch.setattr(system, "follow", killed)
    how = installed.update(NEXT)
    assert how["state"] == "failed" and how["went_back"] and "without saying why (-9)" in how["reason"]
    assert current(system) == first and system.runs and not system.path(NOTE).exists()


@linux
@pytest.mark.parametrize("undone", [True, False])
def test_ctrl_c_in_the_middle_of_an_update(system, installed, monkeypatch, undone):
    """The installer gets it too. It may be ended before it put things back, or it did that."""
    first, follow, undo = current(system), system.follow, switch.undo

    def interrupted(command, folder, line):
        with monkeypatch.context() as patched:
            patched.setattr(switch, "_start", raises(KeyboardInterrupt))
            if not undone:
                patched.setattr(switch, "undo", raises(KeyboardInterrupt))
            follow(command, folder, line)

    monkeypatch.setattr(system, "follow", interrupted)
    with pytest.raises(KeyboardInterrupt):
        installed.update(NEXT)
    assert current(system) == first and system.runs and not system.path(NOTE).exists() and switch.undo is undo
    how = written(system)
    assert how["state"] == "failed" and how["went_back"] and how["reason"] == "It was interrupted"


def raises(error):
    def raising(*arguments, **more):
        raise error

    return raising


@linux
def test_what_is_written_when_it_was_cut_off_after_it_had_worked(system, installed, monkeypatch):
    """The new version runs, and only the end of its installer is missing: that isn't an update that failed."""
    folder, first = system.path("/var/lib/mycodo-update"), current(system)
    for begin in (lambda: installed.update(NEXT), installed.back):
        ran = current(system)
        begin()
        assert current(system) != ran
        how = written(system)
        assert how["state"] == "done" and how["from"]["release"] == ran
        cut = json.dumps({key: value for key, value in how.items() if key != "ended"} | {"state": "running"})
        (folder / "progress.json").write_text(cut, encoding="utf-8")
        after = update.progress(folder, "another-boot", current(system))
        assert after["state"] == "done" and after["remark"] == update.CUT_OFF_AFTER and "reason" not in after
        # The same when only the service was ended
        update.cut_off(system, False, "It was ended in the middle of it")
        after = written(system)
        assert after["state"] == "done" and after["remark"] == update.CUT_OFF_AFTER and after["ended"]
    assert current(system) == first
    # Interrupted by then, at the command line
    follow = system.follow

    def interrupted(command, folder, line):
        follow(command, folder, line)
        raise KeyboardInterrupt

    monkeypatch.setattr(system, "follow", interrupted)
    with pytest.raises(KeyboardInterrupt):
        installed.update(NEXT)
    how = written(system)
    assert current(system) != first and how["state"] == "done" and how["remark"] == "It was interrupted"


@linux
def test_what_is_written_when_the_computer_was_restarted_in_the_middle(system, installed):
    folder, release = system.path("/var/lib/mycodo-update"), current(system)
    assert update.progress(folder, "this-boot", release) is None
    installed.update(NEXT)
    installed.back()
    how = written(system) | {"kind": "update", "state": "running", "step": "building"}
    how["from"]["release"] = release
    (folder / "progress.json").write_text(json.dumps(how), encoding="utf-8")
    assert update.progress(folder, "this-boot", release)["state"] == "running"
    after = update.progress(folder, "another-boot", release)
    assert after["state"] == "failed" and not after["went_back"] and after["reason"] == update.CUT_OFF
    # One that was undone at the start of the system is written as that
    update.cut_off(system, True, update.CUT_OFF)
    after = update.progress(folder, "another-boot", release)
    assert after["state"] == "failed" and after["went_back"] and after["reason"] == update.CUT_OFF
    # One that had ended by then is left as it is
    update.cut_off(system, True, "something else")
    assert update.progress(folder, "this-boot", release)["reason"] == update.CUT_OFF
    (folder / "progress.json").write_text("half", encoding="utf-8")
    assert update.progress(folder, "this-boot", release) is None


@linux
def test_one_update_at_a_time(system, installed):
    with update.one_update(system), pytest.raises(AdminError, match="An update is being done already"):
        installed.update(NEXT)
    # An install by hand holds the installer's own lock: going back waits for nobody either
    with install.one_at_a_time(system):
        how = installed.back()
    assert how["state"] == "failed" and "Another mycodo-admin install" in how["reason"] and system.runs


# The service


@pytest.fixture
def service(installed, system):
    path = system.root.parent / "update.sock"
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    listener.listen()
    running = Service(installed, listener, idle=30.0)
    ended = threading.Event()

    def run():
        # Its socket is closed when the test is over
        with contextlib.suppress(OSError, ValueError):
            running.run()
        ended.set()

    threading.Thread(target=run, daemon=True).start()
    running.path, running.ended = path, ended
    yield running
    running._idle = 0
    running.stop()
    listener.close()


def ask(asked, path):
    return asyncio.run(update.ask(asked, path))


def finished(system):
    until = time.monotonic() + 20
    while time.monotonic() < until:
        file = system.path("/var/lib/mycodo-update/progress.json")
        if file.exists() and (how := written(system))["state"] != "running":
            return how
        time.sleep(0.02)
    raise AssertionError("It never ended")


@linux
def test_a_question_can_be_dropped(tmp_path):
    """The web server is told to stop while GitHub takes its time: it doesn't wait for the answer."""
    path = tmp_path / "update.sock"
    with contextlib.closing(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)) as listener:
        listener.bind(str(path))
        listener.listen()

        async def dropped():
            asked = asyncio.create_task(update.ask({"ask": "look"}, path))
            await asyncio.sleep(0.05)
            asked.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asked
            with pytest.raises(AdminError, match="doesn't answer$"):
                await update.ask({"ask": "look"}, path, timeout=0.05)

        began = time.monotonic()
        asyncio.run(dropped())
        assert time.monotonic() - began < 5


@linux
def test_the_service_does_what_its_asked(system, service):
    assert ask({"ask": "look"}, service.path)["looked"]["commit"] == NEXT
    assert ask({"ask": "update", "commit": NEXT}, service.path) == {"begun": True}
    assert finished(system)["state"] == "done" and current(system).endswith(NEXT[:9])
    assert ask({"ask": "back"}, service.path) == {"begun": True}
    # The page that asked finds how this one goes, never how the last one ended
    how = finished(system)
    assert how["kind"] == "back" and how["state"] == "done" and current(system).endswith(COMMIT[:9])


@linux
@pytest.mark.parametrize(
    "asked",
    [
        {"ask": "install", "from": "/tmp/x"},
        {"ask": "update"},
        {"ask": "update", "commit": "master"},
        {"ask": "update", "commit": NEXT[:9]},
        {"ask": "update", "commit": [NEXT]},
        {"ask": "update", "commit": NEXT, "from": "http://example.com"},
        {"ask": "look", "at": "http://example.com"},
        {"ask": "back", "to": "x"},
        {},
        ["look"],
        "look",
    ],
)
def test_the_service_understands_nothing_else(system, service, asked, github):
    first = current(system)
    with pytest.raises(AdminError, match="isn't a request"):
        ask(asked, service.path)
    assert not github.asked and current(system) == first and not service.busy


@linux
def test_a_request_that_isnt_whole_or_too_long(service, monkeypatch):
    monkeypatch.setattr(update, "REQUEST_TIMEOUT", 0.3)
    for sent in (
        b"",
        b"{",
        b"not json\n",
        b"[" * 1024,
        b'{"ask": "look", "x": "' + b"y" * 5000 + b'"}\n',
        b"\xff\xfe\n",
    ):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.connect(str(service.path))
            connection.sendall(sent)
            connection.settimeout(5)
            try:
                got = connection.recv(1000)
            except ConnectionError:
                # It ended with some of it unread
                continue
            assert json.loads(got) == {"error": "That isn't a request"}
    # And one that connects and goes away
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.connect(str(service.path))
    assert ask({"ask": "look"}, service.path)["looked"]["state"] == "update"


@linux
def test_a_second_request_while_an_update_is_being_done(system, service, monkeypatch):
    follow, told = system.follow, threading.Event()

    def slowly(command, folder, line):
        assert told.wait(20)
        return follow(command, folder, line)

    monkeypatch.setattr(system, "follow", slowly)
    ask({"ask": "update", "commit": NEXT}, service.path)
    for asked in ({"ask": "update", "commit": NEXT}, {"ask": "back"}, {"ask": "look"}):
        with pytest.raises(AdminError, match="An update is being done"):
            ask(asked, service.path)
    assert written(system)["state"] == "running"
    told.set()
    assert finished(system)["state"] == "done"


@linux
def test_the_service_told_to_stop_ends_the_installer_and_waits(system, service, monkeypatch):
    stopped = threading.Event()

    def follow(command, folder, line):
        line(f"{update.STEP_MARK}building")
        assert stopped.wait(20)
        return 130, "mycodo-admin: interrupted\n"

    monkeypatch.setattr(system, "follow", follow)
    monkeypatch.setattr(system, "stop_following", stopped.set)
    ask({"ask": "update", "commit": NEXT}, service.path)
    service.stop()
    how = written(system)
    assert how["state"] == "failed" and how["reason"] == "interrupted" and not how["went_back"] and system.runs


@linux
def test_the_service_ends_when_nobody_asks(system, installed):
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    with listener:
        listener.bind(str(system.root.parent / "idle.sock"))
        listener.listen()
        # And cleans up after one that was killed in the middle
        folder = system.path("/var/lib/mycodo-update")
        (folder / "progress.json").write_text(json.dumps({"state": "running", "boot": "this-boot"}), encoding="utf-8")
        Service(installed, listener, idle=0.1).run()
        assert written(system)["state"] == "failed" and "ended in the middle" in written(system)["reason"]


@linux
def test_a_service_that_isnt_there_is_said(tmp_path):
    with pytest.raises(AdminError, match="The service that updates Mycodo doesn't answer"):
        ask({"ask": "look"}, tmp_path / "none.sock")


# The command


@linux
def test_the_command_asks_before_it_changes_anything(system, installed, github, monkeypatch):
    monkeypatch.setattr(update, "GitHub", lambda stand_in: GitHub(github.url))
    first, said = current(system), []
    with pytest.raises(AdminError, match="nobody to ask.*update --yes"):
        update.update(system, yes=False, say=said.append)
    assert "  Mycodo 9: the <third> (#1768)" in said and "changed Mycodo's own code" not in "".join(said)
    assert f"There's a newer version: commit {NEXT[:9]} of 2026-12-29T22:00:00Z. New in it:" in said
    beyond = f"Master is further than this update: the tests of its newest commit, {LATER[:9]}, are still running. "
    assert f"{beyond}Not in this version:" in said and "  Its tests still run (#1769)" in said
    assert "The settings are changed for it" in said[-1] and '"When Mycodo stops"' in said[-2]
    system.typed = ["n"]
    assert update.update(system, yes=False, say=said.append) == 0 and said[-1] == "Nothing was changed"
    assert current(system) == first
    system.typed = ["y"]
    assert update.update(system, yes=False, say=said.append) == 0 and current(system) != first
    assert (
        update.update(system, yes=False, say=said.append) == 0 and "is up to date: there's no newer commit" in said[-3]
    )
    system.typed = [""]
    assert update.back(system, yes=False, say=said.append) == 0 and said[-1] == "Nothing was changed"
    assert f"Go back to release {first}" in system.asked[-1]
    assert update.back(system, yes=True, say=said.append) == 0 and current(system) == first
    with pytest.raises(AdminError, match="no version to go back to"):
        update.back(system, yes=True)
    github.instead = 500
    system.path("/var/lib/mycodo-update/looked.json").unlink()
    with pytest.raises(AdminError, match="GitHub answered with an error"):
        update.update(system, yes=True, say=quiet)
    system.root_user = False
    for command in (update.update, update.back):
        with pytest.raises(AdminError, match="needs root"):
            command(system, yes=True)


@linux
def test_a_command_is_followed_line_by_line_and_told_to_stop(tmp_path):
    import sys

    from mycodo.admin.system import System

    system, lines = System(), []
    program = "import sys\nprint('one'); print('two', flush=True); print('a complaint', file=sys.stderr); sys.exit(3)"
    assert system.follow([sys.executable, "-c", program], tmp_path, lines.append) == (3, "a complaint\n")
    assert lines == ["one", "two"]
    with pytest.raises(AdminError, match="couldn't be run"):
        system.follow(["/not/there"], tmp_path, lines.append)
    # One that puts something back before it ends is waited for
    waits = (
        # Written past the buffer: the signal can come while "ready" is still on its way out of it
        "import os, signal, time\n"
        "def told(*a):\n time.sleep(0.3); os.write(1, b'put back\\n'); os._exit(5)\n"
        "signal.signal(signal.SIGTERM, told); print('ready', flush=True); time.sleep(30)"
    )

    def stop(line):
        lines.append(line)
        if line == "ready":
            system.stop_following()

    assert system.follow([sys.executable, "-c", waits], tmp_path, stop) == (5, "") and lines[-1] == "put back"

    def interrupted(line):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        system.follow([sys.executable, "-c", waits], tmp_path, interrupted)
    system.stop_following()


def test_the_archive_that_is_played_is_as_githubs(github):
    """What's tested with is what GitHub sends: a folder named after the commit, which is in the comment too."""
    with tarfile.open(fileobj=io.BytesIO(github.archive(NEXT))) as archive:
        assert archive.pax_headers["comment"] == NEXT and archive.getnames()[0].startswith(f"Mycodo-{NEXT}/")
