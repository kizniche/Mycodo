"""Going from one release to another: cut off at any moment, the one before runs again with its settings."""

import contextlib
import json
import os
import sys
from pathlib import Path

import pytest

from mycodo.admin import install, switch, update
from mycodo.admin.system import NOTE, UNDOER, AdminError, Result
from tests.admin.conftest import DAEMON, linux
from tests.admin.test_install import quiet, releases

UNITS = "/etc/systemd/system"


class PowerCut(BaseException):
    """The computer is off: nothing that's in the middle of something gets to do anything more."""


class Power:
    """Cuts the power before the n-th thing that's done to the disk or to the system."""

    def __init__(self, monkeypatch, system) -> None:
        self.left = None
        self.used = 0
        for name in ("rename", "replace", "unlink", "symlink", "fsync", "mkdir", "rmdir"):
            real = getattr(os, name)
            monkeypatch.setattr(os, name, self._watched(real))
        system.effects.insert(0, lambda words, env: self.use())
        sync = system.sync
        monkeypatch.setattr(system, "sync", self._watched(sync))

    def _watched(self, real):
        def watched(*arguments, **more):
            self.use()
            return real(*arguments, **more)

        return watched

    def use(self) -> None:
        self.used += 1
        if self.left is not None:
            if self.left == 0:
                raise PowerCut
            self.left -= 1

    @contextlib.contextmanager
    def for_only(self, steps):
        self.left, self.used = steps, 0
        try:
            yield
        finally:
            self.left = None


@pytest.fixture
def settings_file(system):
    file = system.path("/var/lib/mycodo/mycodo.db")
    file.parent.mkdir(parents=True)
    return file


@pytest.fixture
def programs(system):
    """What the releases' own programs do with the settings database: it's text here, and the version is in it."""
    power = []

    def run(words, env):
        def write(file, text):
            for one in power:
                one.use()
            assert not file.exists() or file.name == "mycodo.db"
            file.write_text(text, encoding="utf-8")

        if "--upgrade-database" in words:
            database = system.path("/var/lib/mycodo/mycodo.db")
            text = database.read_text(encoding="utf-8")
            write(Path(words[words.index("--copy-to") + 1]), text)
            write(database, text.replace("v1", "v2"))
        elif "--copy-database" in words:
            text = Path(words[words.index("--copy-database") + 1]).read_text(encoding="utf-8")
            write(Path(words[words.index("--copy-to") + 1]), text)

    system.effects.append(run)
    return power


def units(system):
    return {file.name: file.read_text(encoding="utf-8") for file in system.path(UNITS).iterdir()}


# What looks after the installation: it may stay beside a release that doesn't have it, where it does nothing
CARE = {"mycodo-recover.service", "mycodo-update.service", "mycodo-update.socket"}


def cared_for(system):
    return CARE & set(units(system))


def state(system, database):
    """Everything that belongs together: the release, its unit files and its settings."""
    release = switch.current(system)
    wal = database.with_name("mycodo.db-wal")
    return (
        release and release.name,
        # Nor half of one, under the name it has while it's written
        {name: text for name, text in units(system).items() if name.removeprefix(".").removesuffix(".new") not in CARE},
        database.read_text(encoding="utf-8") if database.exists() else None,
        wal.read_text(encoding="utf-8") if wal.exists() else None,
    )


def boots(system, database, power=None, cut=None):
    """The system starts: what was cut off is undone first, by a service that only runs when there's a note."""
    system.running = {"nginx"}
    if not system.path(NOTE).exists():
        return
    # Without it nobody reads the note
    assert (system.path(UNITS) / "mycodo-recover.service").exists()
    # The release whose program does it is there, and whole
    undoer = system.path(UNDOER)
    assert (undoer / "venv/bin/mycodo-daemon").exists() and (undoer / "uv").exists()
    before = len(system.commands)
    with power.for_only(cut) if power else contextlib.nullcontext():
        switch.recover(system, quiet, at_boot=True)
    # systemd starts Mycodo after this: starting or stopping it here would wait for itself
    done = [words for words in system.commands[before:] if words[:2] in (["systemctl", "start"], ["systemctl", "stop"])]
    assert all(words[2] == "--no-block" for words in done)
    if done:
        # Each that has a unit file: one that was only put back now isn't among what the system starts by itself
        there = {name for name in units(system) if name.endswith((".service", ".socket"))}
        assert set(done[-1][3:]) == there - {
            "mycodo-recover.service",
            "mycodo-update.service",
            "mycodo-modules.service",
        }


def older(system):
    """Have the release that's installed look older: other unit files, and none for updating or undoing that."""
    folder = system.path(UNITS)
    for name in CARE:
        (folder / name).unlink()
    file = folder / "mycodo-daemon.service"
    file.write_text(file.read_text(encoding="utf-8").replace("Mycodo daemon", "Mycodo daemon, an older one"), "utf-8")


@linux
@pytest.mark.parametrize("new_database", [False, True])
def test_the_power_cut_at_any_moment(system, ready, settings_file, programs, monkeypatch, new_database):
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    install.install(system, options, quiet)
    older(system)
    settings_file.write_text("settings of v1", encoding="utf-8")
    wal = settings_file.with_name("mycodo.db-wal")
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True, new_database=new_database)
    power = Power(monkeypatch, system)
    programs.append(power)
    undone = finished = 0
    for steps in range(500):
        if new_database:
            wal.write_text("the last changes", encoding="utf-8")
        before = state(system, settings_file)
        try:
            with power.for_only(steps):
                install.install(system, options, quiet)
        except PowerCut:
            pass
        else:
            break
        boots(system, settings_file)
        after = state(system, settings_file)
        if after == before:
            undone += 1
        else:
            # Only once the new release had answered: then all of it is the new one's
            finished += 1
            assert after[0] != before[0] and "an older one" not in after[1]["mycodo-daemon.service"]
            assert cared_for(system) == CARE
            assert after[2] == (None if new_database else "settings of v2")
            # From the start again, for the moments that are left
            file = settings_file
            file.write_text("settings of v1", encoding="utf-8")
            older(system)
        assert not system.path(NOTE).exists()
        # The system runs again
        system.running |= {"mycodo-daemon.service", "mycodo-web.service", "mycodo-web.socket", "mycodo-modules.socket"}
    else:
        pytest.fail("It never came to an end")
    assert undone > 30 and finished > 2
    assert switch.before(system) is not None


@linux
def test_the_power_cut_again_while_its_being_undone(system, ready, settings_file, programs, monkeypatch):
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), quiet)
    older(system)
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True, new_database=True)
    wal = settings_file.with_name("mycodo.db-wal")
    power = Power(monkeypatch, system)
    settings_file.write_text("settings of v1", encoding="utf-8")
    wal.write_text("the last changes", encoding="utf-8")
    before = state(system, settings_file)

    def cut_while_starting(words, env):
        if words[:3] == ["systemctl", "start", "mycodo-daemon.service"]:
            # The new release has made settings of its own by then
            settings_file.write_text("empty settings of v2", encoding="utf-8")
            wal.write_text("changes of v2", encoding="utf-8")
            raise PowerCut

    def nothing(*arguments, **more):
        raise PowerCut

    for steps in range(200):
        system.effects.append(cut_while_starting)
        with monkeypatch.context() as patched:
            # Nothing more is done once it's off
            patched.setattr(switch, "undo", nothing)
            with pytest.raises(PowerCut):
                install.install(system, options, quiet)
        system.effects.pop()
        assert system.path(NOTE).exists()
        try:
            boots(system, settings_file, power, steps)
        except PowerCut:
            boots(system, settings_file)
            assert state(system, settings_file) == before
        else:
            break
    else:
        pytest.fail("It never came to an end")
    assert steps > 10 and state(system, settings_file) == before


@linux
def test_the_note_is_on_the_disk_before_anything_changes(system, ready, settings_file, programs, monkeypatch):
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    install.install(system, options, quiet)
    older(system)
    done = []
    write_whole, sync = switch.write_whole, system.sync

    def written(file, text, mode, own=None):
        done.append(file.name)
        write_whole(file, text, mode, own)

    monkeypatch.setattr(switch, "write_whole", written)
    monkeypatch.setattr(system, "sync", lambda: (done.append("sync"), sync()))
    install.install(system, options, quiet)
    note = done.index(system.path(NOTE).name)
    # First what reads it, and all of the new release. The folder's list of files is on the disk with the second.
    assert done[note - 2 : note + 2] == ["mycodo-recover.service", "sync", system.path(NOTE).name, "sync"]
    assert "mycodo-daemon.service" in done[note:] and "mycodo-daemon.service" not in done[:note]


@linux
def test_going_back_that_cant_be_tidied_up_has_worked(system, ready, settings_file, monkeypatch):
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    for _ in range(2):
        install.install(system, options, quiet)
    before = switch.before(system).release

    def full(*arguments):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(switch, "remove_old_copies", full)
    said = []
    switch.go_back(system, install.config.load(system.path("/etc/mycodo/mycodo.toml")), said.append)
    assert switch.current(system).name == before and "No space left" in said[-2] and said[-1].endswith("runs again")


def test_copies_that_were_cut_off_are_removed(system):
    folder = system.path("/var/lib/mycodo")
    folder.mkdir(parents=True)
    mine = [f"mycodo.db.before-dev-20261229-12000{number}-abcdef012" for number in range(4)]
    others = ["mycodo.db", "mycodo.db.before-groups", "mycodo.db.before-groups.unfinished", "notes.unfinished"]
    half = [f"{mine[0]}.unfinished", f"{mine[0]}.unfinished-journal", "mycodo.db.before-dev-20261229-130000.unfinished"]
    for name in (*mine, *others, *half):
        (folder / name).write_text("x", encoding="utf-8")
    switch.remove_old_copies(system, folder / "mycodo.db", quiet)
    assert sorted(file.name for file in folder.iterdir()) == sorted([*mine[1:], *others])
    # And the one of a switch that's undone
    (folder / f"{mine[1]}-new.unfinished").write_text("half", encoding="utf-8")
    switch._database_back(folder / "mycodo.db", folder / f"{mine[1]}-new")
    assert not list(folder.glob("*new.unfinished")) and (folder / "mycodo.db").exists()


@linux
def test_going_back_to_the_release_before(system, ready, settings_file, programs, monkeypatch):
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    install.install(system, options, quiet)
    settings_file.write_text("settings of v1", encoding="utf-8")
    settings = install.config.load(system.path("/etc/mycodo/mycodo.toml"))
    with pytest.raises(AdminError, match="There's no version to go back to"):
        switch.go_back(system, settings, quiet)
    older(system)
    before = state(system, settings_file)
    install.install(system, options, quiet)
    new = state(system, settings_file)
    assert new[0] != before[0] and new[2] == "settings of v2"

    # The settings weren't changed for the new one, it says: they stay, with everything that was changed since
    system.answers[f"{system.path('/opt/mycodo/releases')}/{new[0]}/venv/bin/mycodo-daemon --settings-changed"] = (
        Result(0, "no\n", "")
    )
    settings_file.write_text("settings of v2, changed since", encoding="utf-8")
    said, steps = [], []
    switch.go_back(system, settings, said.append, steps.append)
    now = state(system, settings_file)
    assert now[0] == before[0] and now[1] == before[1] and now[2] == "settings of v2, changed since"
    # Taken away in the end: that release doesn't have it
    assert not cared_for(system)
    # The button's socket too, and it's stopped: its service, which may be what did all this, isn't
    stopped = [words[2:] for words in system.commands if words[:2] == ["systemctl", "stop"]]
    assert stopped[-1] == ["mycodo-update.socket"] and ["mycodo-update.service"] not in stopped
    assert steps == ["stopping", "settings", "starting"] and system.runs
    assert said[-1] == f"Mycodo {before[0]} runs again"
    # Once: the newer one isn't "before" the older one
    with pytest.raises(AdminError, match="There's no version to go back to"):
        switch.go_back(system, settings, quiet)


@linux
def test_going_back_with_the_settings_and_cut_off_at_any_moment(system, ready, settings_file, programs, monkeypatch):
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    install.install(system, options, quiet)
    settings_file.write_text("settings of v1", encoding="utf-8")
    settings = install.config.load(system.path("/etc/mycodo/mycodo.toml"))
    older(system)
    old = state(system, settings_file)
    install.install(system, options, quiet)
    settings_file.write_text("settings of v2, changed since", encoding="utf-8")
    new = state(system, settings_file)
    power = Power(monkeypatch, system)
    programs.append(power)
    names = iter(f"dev-20990101-{number:06}" for number in range(100000))
    aside_for = switch.aside_for
    monkeypatch.setattr(switch, "aside_for", lambda database, release: aside_for(database, next(names)))
    undone = 0
    for steps in range(300):
        said = []
        try:
            with power.for_only(steps):
                switch.go_back(system, settings, said.append)
        except PowerCut:
            pass
        else:
            break
        boots(system, settings_file)
        after = state(system, settings_file)
        if after != new:
            # The older one had answered by then
            assert after == old
            break
        undone += 1
        assert switch.before(system).release == old[0] and len(releases(system)) == 2
        system.running |= {"mycodo-daemon.service", "mycodo-web.service", "mycodo-web.socket", "mycodo-modules.socket"}
    assert undone > 15 and state(system, settings_file) == old
    # What was changed since isn't lost altogether: it's in a copy
    copies = [file.read_text(encoding="utf-8") for file in settings_file.parent.glob("mycodo.db.before-dev-2099*")]
    assert "settings of v2, changed since" in copies


@linux
def test_a_release_before_that_doesnt_start_doesnt_take_the_newer_one(system, ready, settings_file, monkeypatch):
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    for _ in range(2):
        install.install(system, options, quiet)
    new = state(system, settings_file)
    settings = install.config.load(system.path("/etc/mycodo/mycodo.toml"))
    monkeypatch.setattr(
        switch, "daemon_status", lambda socket: DAEMON if switch.current(system).name == new[0] else None
    )
    monkeypatch.setattr(switch, "HEALTH_TIMEOUT", 0.2)
    with pytest.raises(AdminError, match="didn't answer"):
        switch.go_back(system, settings, quiet)
    # Both are still there: the one that runs, and the one that didn't start, to look at
    assert state(system, settings_file) == new and system.runs and len(releases(system)) == 2


@linux
def test_an_older_release_that_doesnt_start_doesnt_cost_the_button(system, ready, settings_file, monkeypatch):
    """The one that's gone back to doesn't have it, and doesn't come up: nothing of it was touched by then."""
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    install.install(system, options, quiet)
    older(system)
    install.install(system, options, quiet)
    new, files = switch.current(system).name, units(system)
    monkeypatch.setattr(switch, "daemon_status", lambda socket: DAEMON if switch.current(system).name == new else None)
    monkeypatch.setattr(switch, "HEALTH_TIMEOUT", 0.2)
    before = len(system.commands)
    with pytest.raises(AdminError, match="didn't answer"):
        switch.go_back(system, install.config.load(system.path("/etc/mycodo/mycodo.toml")), quiet)
    assert units(system) == files and system.runs
    touched = [words for words in system.commands[before:] if CARE & set(words) and words[1] != "enable"]
    assert touched == []


@linux
def test_a_button_whose_service_still_runs_from_before(system, ready):
    """Its socket can't be started then, until that has ended."""
    options, tried = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), []

    def refused(words, env):
        if words[:3] == ["systemctl", "start", "mycodo-update.socket"]:
            tried.append(words)
            system.answers["systemctl start mycodo-update.socket"] = Result(int(len(tried) == 1), "", "refusing")

    system.effects.append(refused)
    said = []
    install.install(system, options, said.append)
    assert len(tried) == 2 and ["systemctl", "stop", "mycodo-update.service"] in system.commands
    assert not any("doesn't work" in line for line in said)
    # An update is being done, which this install can be part of: it isn't ended by that
    system.effects.remove(refused)
    system.answers["systemctl start mycodo-update.socket"] = Result(1, "", "refusing")
    del system.commands[:]
    with update.one_update(system):
        install.install(system, options, said.append)
    assert ["systemctl", "stop", "mycodo-update.service"] not in system.commands
    assert any("doesn't work" in line for line in said)


@linux
def test_an_install_that_was_killed_is_put_right_by_the_next(system, ready, settings_file, programs, monkeypatch):
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    install.install(system, options, quiet)
    settings_file.write_text("settings of v1", encoding="utf-8")
    first = releases(system)[0]

    def killed(*arguments):
        raise PowerCut

    with monkeypatch.context() as patched:
        patched.setattr(switch, "_point_to", killed)
        patched.setattr(switch, "undo", killed)
        with pytest.raises(PowerCut):
            install.install(system, options, quiet)
    assert not system.active and settings_file.read_text(encoding="utf-8") == "settings of v2"
    said = []
    install.install(system, options, said.append)
    assert any(line.endswith("was cut off") for line in said) and f"Putting the release before back: {first}" in said
    assert system.runs and settings_file.read_text(encoding="utf-8") == "settings of v2"
    assert switch.before(system).release == first


@linux
def test_a_note_that_cant_be_read_isnt_a_switch(system, ready):
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), quiet)
    for text in ("", "[]"):
        system.path(NOTE).write_text(text, encoding="utf-8")
        assert switch.recover(system, quiet) is False
        assert not system.path(NOTE).exists() and system.runs
    # Nor is what the last switch left, when it's of another release than the one that runs
    system.path(switch.BEFORE).write_text(
        json.dumps({"of": "another", "release": releases(system)[0], "copy": None, "at": "2026-12-29T00:00:00+00:00"}),
        encoding="utf-8",
    )
    assert switch.before(system) is None


def test_a_note_of_a_newer_version_isnt_thrown_away(system, ready):
    """This version can't undo that switch. It's known when the system starts, by the one that can."""
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), quiet)
    text = json.dumps({"release": "x", "previous": None, "more": 1})
    system.path(NOTE).write_text(text, encoding="utf-8")
    with pytest.raises(AdminError, match="restart it"):
        switch.recover(system, quiet)
    assert switch.cut_off(system) and system.path(NOTE).read_text(encoding="utf-8") == text


@linux
@pytest.mark.parametrize("how", ["works", "fails", "missing"])
def test_a_cut_is_undone_by_the_newer_release(system, ready, settings_file, programs, monkeypatch, how):
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    install.install(system, options, quiet)
    settings_file.write_text("settings of v1", encoding="utf-8")
    first = releases(system)[0]
    # What the newer one has in its unit file isn't left behind
    changed = install.UNITS_TEXTS | {"mycodo-recover.service": "the newer one's"}

    def killed(*arguments, **more):
        raise PowerCut

    with monkeypatch.context() as patched:
        patched.setattr(install, "UNITS_TEXTS", changed)
        patched.setattr(switch, "_start", killed)
        patched.setattr(switch, "undo", killed)
        with pytest.raises(PowerCut):
            install.install(system, options, quiet)
    program = system.path(UNDOER) / "venv/bin/mycodo-admin"
    if how != "missing":
        program.write_text("", encoding="utf-8")
    asked = []

    def newer(words, env):
        if words[0] == str(program):
            asked.append(words[1:])
            if how == "works":
                switch.recover(system, quiet)

    system.effects.append(newer)
    assert switch.undo_a_cut(system, quiet)
    assert asked == ([] if how == "missing" else [["recover", "--for-another"]])
    assert switch.current(system).name == first and system.runs and not switch.cut_off(system)
    assert settings_file.read_text(encoding="utf-8") == "settings of v1"
    assert units(system)["mycodo-recover.service"] == install.UNITS_TEXTS["mycodo-recover.service"]
    assert not switch.undo_a_cut(system, quiet)


def test_a_file_is_written_whole(tmp_path, monkeypatch):
    from mycodo.admin.system import write_whole

    file = tmp_path / "a.json"
    write_whole(file, "as before", 0o644)

    def full(*arguments):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(OSError, match="No space left"):
        write_whole(file, "half", 0o644)
    monkeypatch.undo()
    assert file.read_text(encoding="utf-8") == "as before"
    # What that one left is no hindrance
    write_whole(file, "after", 0o600)
    assert file.read_text(encoding="utf-8") == "after" and [one.name for one in tmp_path.iterdir()] == ["a.json"]
    assert sys.platform == "win32" or file.stat().st_mode & 0o777 == 0o600
