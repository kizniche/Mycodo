"""The pages that update Mycodo. The service that does it is played: what it was asked, and what it wrote."""

import asyncio
import html
import json
import logging
import sqlite3
import time
from datetime import UTC, datetime, timedelta

import pytest

from mycodo.admin.switch import Before
from mycodo.admin.system import UPDATE_STATE, AdminError, System
from mycodo.config import Config
from mycodo.db import DeviceKind
from mycodo.registry import Registry
from mycodo.services import DeviceService, UserService
from mycodo.services.settings import LOOK_FOR_UPDATES, SettingsService
from mycodo.services.statistics import STATISTICS
from mycodo.web import updates
from mycodo.web.app import create_app

from ..conftest import RELAYS
from .conftest import Browser
from .test_devices import Daemon
from .test_pages import QUICK, set_up, token

RUNS, NEXT = "a" * 40, "b" * 40
LOOKED = {
    "runs": RUNS,
    "at": "2026-12-29T10:00:00+00:00",
    "state": "update",
    "commit": NEXT,
    "committed": "2026-12-29T09:00:00Z",
    "compared": True,
    "titles": [[1800, "Notifications"], [1799, "A <b>graph</b>"]],
    "commits": 5,
    "settings": "no",
}


class Updating(updates.Updating):
    def __init__(self, folder):
        super().__init__(System(folder), folder / "release")
        self.asked, self.refuses, self.previous = [], "", None

    async def ask(self, request, timeout=0.0):
        self.asked.append(request)
        if self.refuses:
            raise AdminError(self.refuses)
        return {}

    def before(self):
        return self.previous

    def wrote(self, name, **what):
        folder = self.system.path(UPDATE_STATE)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(json.dumps(what), encoding="utf-8")

    def going(self, **what):
        self.wrote("progress.json", **{"kind": "update", "state": "running", "step": "building", "boot": "one"} | what)


@pytest.fixture
def updating(tmp_path):
    (tmp_path / "release").mkdir()
    about = {"version": "9.0.0.dev0", "commit": RUNS, "committed": "2026-12-28T09:00:00Z"}
    (tmp_path / "release/release.json").write_text(json.dumps(about), encoding="utf-8")
    boot = tmp_path / "proc/sys/kernel/random/boot_id"
    boot.parent.mkdir(parents=True)
    boot.write_text("one\n", encoding="ascii")
    return Updating(tmp_path)


@pytest.fixture
def client(database, tmp_path, updating, write_module):
    registry = Registry.with_builtin()
    registry.add_file(write_module(RELAYS, "relays.py"))
    daemon = Daemon()
    config = Config(data_dir=tmp_path, run_dir=tmp_path / "run")
    app = create_app(config, database=database, daemon=daemon, hasher=QUICK, registry=registry, updating=updating)
    client = Browser(app)
    client.daemon, client.users = daemon, UserService(database, hasher=QUICK)
    client.devices, client.settings = DeviceService(database, registry), SettingsService(database)
    set_up(client)
    yield client
    client.close()


def send(client, address, page="/system", **fields):
    return client.post(address, data={"csrf": token(client.get(page)), **fields})


def test_an_admin_sees_the_statistics_and_turns_them_off_and_on(client):
    page = client.get("/system").text
    assert "Anonymous statistics" in page and 'name="send" value="true" data-submit-on-change checked' in page
    assert send(client, "/system/statistics").headers["location"] == "/system#statistics"
    assert client.settings.get(STATISTICS) == "off"
    assert 'name="send" value="true" data-submit-on-change>' in client.get("/system").text
    send(client, "/system/statistics", send="true")
    assert client.settings.get(STATISTICS) == "on"


def test_what_is_sent_can_be_looked_at(client):
    assert '<a href="/system/statistics">View collected statistics</a>' in client.get("/system").text
    page = client.get("/system/statistics").text
    assert "This is what's sent next" in html.unescape(page) and "Mycodo_revision,anonymous_id=" in page
    client.settings.set(STATISTICS, "off")
    assert "Sending is turned off." in client.get("/system/statistics").text
    client.settings.set(STATISTICS, "on")
    client.settings.set("statistics.sent", "2027-01-05T12:00:00+00:00")
    client.settings.set("statistics.report", "exactly=this <b>")
    page = client.get("/system/statistics").text
    assert '<pre class="code">exactly=this &lt;b&gt;</pre>' in page and "2027-01-05T12:00:00+00:00" in page
    assert "2027-01-05T12:00:00+00:00" in client.get("/system").text


def test_turning_the_statistics_off_needs_the_forms_token(client):
    assert client.post("/system/statistics", data={}).status_code == 403
    assert client.settings.get(STATISTICS) == "on"


def test_the_system_page_says_which_version_runs_and_whether_there_is_another(client, updating):
    page = client.get("/system").text
    assert "aaaaaaaaa" in page and "2026-12-28T09:00:00Z" in page
    assert "hasn&#39;t been looked" in page or "hasn't been looked" in page
    assert "/system/update" not in page and "/system/back" not in page
    updating.wrote("looked.json", **LOOKED)
    page = client.get("/system").text
    assert "There's an update." in page and "Notifications" in page and 'href="/system/update"' in page
    assert "A &lt;b&gt;graph&lt;/b&gt;" in page
    updating.wrote("looked.json", **LOOKED | {"state": "current"})
    page = client.get("/system").text
    assert "Mycodo is up to date" in page and 'href="/system/update"' not in page
    # GitHub couldn't be asked the last time: what was found before stays, and why is said
    updating.wrote("looked.json", **LOOKED | {"error": "GitHub can't be reached"})
    page = client.get("/system").text
    assert "There's an update." in page and "GitHub can&#39;t be reached" in page
    # What was found for another version says nothing about this one
    updating.wrote("looked.json", **LOOKED | {"runs": "c" * 40})
    assert "There's an update." not in client.get("/system").text


BEYOND = [
    ["d" * 40, 1803, "Runs <still>", "running"],
    ["e" * 40, 1802, "Went wrong", "failed"],
    ["f" * 40, None, "No pull request", "stopped"],
]


@pytest.mark.parametrize("page", ["/system", "/system/update"])
def test_which_commit_it_updates_to_and_how_far_master_is_beyond_it(client, updating, page):
    updating.wrote("looked.json", **LOOKED)
    text = client.get(page).text
    assert (
        "Updates to commit" in text and f"/commit/{NEXT}" in text and "bbbbbbbbb" in text and f"/commit/{RUNS}" in text
    )
    assert "It goes to the last commit on master that passed all of Mycodo" in text and "Master is further" not in text
    updating.wrote("looked.json", **LOOKED | {"beyond": BEYOND})
    text = client.get(page).text
    # Only how the newest one stands matters: it contains the others, whatever became of their own tests
    assert "ddddddddd" in text and "whose tests are still running" in text and "tests failed" not in text
    _, _, beyond = text.partition("What you don't get yet:")
    assert "Runs &lt;still&gt;" in beyond and "pull/1802" in beyond and "No pull request" in beyond
    for why, words in (("failed", "whose tests failed"), ("stopped", "whose tests stopped before")):
        updating.wrote("looked.json", **LOOKED | {"beyond": [["d" * 40, 1803, "Newest", why], *BEYOND[1:]]})
        text = client.get(page).text
        assert words in text and "The next commit that passes contains it" in text
    # The one that runs isn't one GitHub knows: there's no page of it
    updating.wrote("looked.json", **LOOKED | {"compared": False})
    text = client.get(page).text
    assert "aaaaaaaaa" in text and f"/commit/{RUNS}" not in text and f"/commit/{NEXT}" in text


def test_up_to_date_and_master_is_further(client, updating):
    updating.wrote("looked.json", **LOOKED | {"state": "current", "beyond": BEYOND[:1]})
    text = client.get("/system").text
    assert "Mycodo is up to date." in text and "no newer commit on master that passed" in text
    assert "Master is further than the version that runs here." in text and "pull/1803" in text
    assert "and maybe more" not in text
    # Not while an update goes on: which one that goes to is on its own page
    updating.wrote("looked.json", **LOOKED | {"beyond": BEYOND})
    updating.going(state="running", step="getting")
    text = client.get("/system").text
    assert "Mycodo is being updated." in text and "Master is further" not in text
    updating.going(state="done", step="starting")
    updating.wrote("looked.json", **LOOKED | {"beyond": BEYOND, "beyond_more": True})
    for path in ("/system", "/system/update"):
        text = client.get(path).text
        assert "Master is further than this update." in text and "and maybe more" in text and "Last looked:" in text


def test_a_mycodo_that_was_not_installed_is_not_updated_from_the_page(client, updating):
    (updating.release / "release.json").unlink()
    page = client.get("/system").text
    assert "wasn't installed with mycodo-admin" in page and "/system/look" not in page


def test_it_is_looked_now_or_once_a_day(client, updating):
    assert send(client, "/system/look").headers["location"] == "/system#updates"
    assert updating.asked == [{"ask": "look"}]
    updating.refuses = "The service that updates Mycodo doesn't answer"
    refused = send(client, "/system/look")
    assert refused.status_code == 503 and "doesn&#39;t answer" in refused.text
    ticked = 'name="daily" value="true" data-submit-on-change checked'
    assert client.settings.get(LOOK_FOR_UPDATES) is True and ticked in client.get("/system").text
    send(client, "/system/look/daily")
    assert client.settings.get(LOOK_FOR_UPDATES) is False
    assert ticked not in client.get("/system").text
    send(client, "/system/look/daily", daily="true")
    assert client.settings.get(LOOK_FOR_UPDATES) is True


def test_once_a_day_and_not_when_it_is_turned_off(client, updating, monkeypatch, caplog):
    settings = client.settings

    def due():
        return updates._is_time(updating, settings)

    now = datetime.now(UTC)
    assert due()
    updating.wrote("looked.json", **LOOKED | {"at": (now - timedelta(hours=23)).isoformat()})
    assert not due()
    # One that failed counts too: GitHub isn't asked every half hour
    old = (now - timedelta(days=3)).isoformat()
    updating.wrote("looked.json", **LOOKED | {"at": old, "tried": (now - timedelta(hours=1)).isoformat()})
    assert not due()
    updating.wrote("looked.json", **LOOKED | {"at": old})
    assert due()
    updating.wrote("looked.json", **LOOKED | {"at": (now + timedelta(days=300)).isoformat()})
    assert due()
    settings.set(LOOK_FOR_UPDATES, False)
    assert not due()
    settings.set(LOOK_FOR_UPDATES, True)
    (updating.release / "release.json").rename(updating.release / "away")
    assert not due()
    (updating.release / "away").rename(updating.release / "release.json")
    # As the web server runs it. A failure isn't the end of it.
    monkeypatch.setattr(updates, "FIRST_CHECK", 0.0)
    monkeypatch.setattr(updates, "CHECK_EVERY", 0.01)
    updating.refuses = "no network"

    async def for_a_moment():
        looking = asyncio.create_task(updates.look_daily(updating, settings))
        until = time.monotonic() + 10
        while len(updating.asked) < 2 and time.monotonic() < until:
            await asyncio.sleep(0.01)
        looking.cancel()

    with caplog.at_level(logging.INFO, "mycodo.web"):
        asyncio.run(for_a_moment())
    assert updating.asked[:2] == [{"ask": "look"}] * 2 and "no network" in caplog.text


def add_relays(client, name="Tent"):
    relays = client.devices.add("output", "test_relays", name=name)
    client.devices.update(relays.id, enabled=True)
    return client.devices.get(relays.id)


def test_what_the_outputs_do_meanwhile_is_said_before(client, updating):
    updating.wrote("looked.json", **LOOKED)
    assert "No output is on now" in client.get("/system/update").text
    tent = add_relays(client)
    relay, dimmer = tent.channels[:2]
    client.daemon.channel_states = {
        relay.id: {"channel": relay.id, "state": "on", "kind": "on_off"},
        dimmer.id: {"channel": dimmer.id, "state": "on", "kind": "pwm", "amount": 40.0},
    }

    def said():
        listed = client.devices.all(DeviceKind.OUTPUT)
        return [
            (one.name.split(", ")[-1], one.now, one.stopped, one.after, one.same)
            for one in updates.meanwhile(listed, client.daemon.channel_states)
        ]

    relay_name = relay.name or str(relay.number)
    dimmer_name = dimmer.name or str(dimmer.number)
    assert said() == [(relay_name, "on", "off", "off", False), (dimmer_name, "40 %", "off", "off", False)]
    client.devices.update_channel(relay.id, settings={"shutdown": "keep", "default": "on"})
    client.devices.update_channel(dimmer.id, settings={"shutdown": 15.0, "default": 0.0})
    assert said() == [(relay_name, "on", "on", "on", True), (dimmer_name, "40 %", "15 %", "off", False)]
    page = client.get("/system/update").text
    assert "Tent, " in page and "40 %" in page and "15 %" in page
    # Off, and it stays off: not worth a line. One that goes on for it is.
    client.daemon.channel_states[relay.id]["state"] = "off"
    client.devices.update_channel(relay.id, settings={"shutdown": "off", "default": "off"})
    assert [one[0] for one in said()] == [dimmer_name]
    client.devices.update_channel(relay.id, settings={"shutdown": "on"})
    assert said()[0] == (relay_name, "off", "on", "off", False)
    # The daemon doesn't say: nothing is made up
    client.daemon.channel_states = {}
    assert said()[0][1] == "unknown"
    client.devices.update(tent.id, enabled=False)
    assert said() == []


def test_an_output_that_is_kept_off_or_on_for_a_time(client, updating):
    updating.wrote("looked.json", **LOOKED)
    tent = add_relays(client)
    relay, dimmer = tent.channels[:2]
    # One without a name goes by its number
    one, two = relay.name, str(dimmer.number)
    for channel in (relay, dimmer):
        client.devices.update_channel(channel.id, settings={"shutdown": "keep", "default": "on"})
    states = client.daemon.channel_states = {
        relay.id: {"channel": relay.id, "state": "off", "hold": "off"},
        dimmer.id: {"channel": dimmer.id, "state": "on", "wanted": {"override": {"state": "off", "until": None}}},
    }

    def said():
        found = updates.meanwhile(client.devices.all(DeviceKind.OUTPUT), states)
        return {line.name.split(", ")[-1]: (line.now, line.stopped, line.after, line.ends) for line in found}

    # Held off for somebody who works on it: off afterwards too, whatever its default state is
    assert said() == {two: ("on", "on", "off", False)}
    # Held off by way of an output that switches it. One that's inverted there isn't kept from anything.
    linked = client.devices.add("output", "linked_outputs", name="Both")
    chosen = [
        {"channel": {"channel": relay.id}, "invert": False},
        {"channel": {"channel": dimmer.id}, "invert": True},
    ]
    client.devices.update(linked.id, options={**linked.options, "outputs": chosen}, enabled=True)
    both = client.devices.get(linked.id).channels[0]
    states.clear()
    states.update({channel.id: {"channel": channel.id, "state": "off"} for channel in (relay, dimmer)})
    states[both.id] = {"channel": both.id, "state": "off", "hold": "off"}
    assert said() == {two: ("off", "off", "on", False)}
    # An override switches that one on, whatever it's set to start as. And what's kept off isn't switched on by the
    # stop either.
    client.devices.update_channel(dimmer.id, settings={"shutdown": "keep", "default": "off"})
    client.devices.update_channel(relay.id, settings={"shutdown": "on", "default": "on"})
    assert said() == {}
    states[both.id] = {"channel": both.id, "state": "off", "wanted": {"override": {"state": "off", "until": None}}}
    assert said() == {two: ("off", "off", "on", False)}
    client.devices.update_channel(dimmer.id, settings={"shutdown": "keep", "default": "on"})
    client.devices.update_channel(relay.id, settings={"shutdown": "keep", "default": "on"})
    # On for a time: that only matters where nothing else is set for it
    states.clear()
    states[relay.id] = {"channel": relay.id, "state": "on", "until": "2026-12-29T11:00:00+00:00"}
    assert said()[one] == ("on", "on", "on", False)
    client.devices.update_channel(relay.id, settings={"shutdown": "keep", "default": "keep"})
    assert said()[one] == ("on", "on", "on", True)
    page = client.get("/system/update").text
    assert "or as soon as Mycodo runs again:" in page and f"Tent, {one}</p>" in page
    timed = {"override": {"state": "on", "until": "2026-12-29T11:00:00+00:00"}}
    states[relay.id] = {"channel": relay.id, "state": "on", "wanted": timed}
    assert said()[one] == ("on", "on", "on", True)
    # Or for a time of an output that switches it. An inverted one goes on then.
    client.devices.update_channel(dimmer.id, settings={"shutdown": "keep", "default": "keep"})
    states.clear()
    states.update({channel.id: {"channel": channel.id, "state": "on"} for channel in (relay, dimmer)})
    states[both.id] = {"channel": both.id, "state": "on", "until": "2026-12-29T11:00:00+00:00"}
    assert said() == {one: ("on", "on", "on", True), two: ("on", "on", "on", False)}
    states.pop(both.id)
    states.pop(dimmer.id)
    states[relay.id] = {"channel": relay.id, "state": "on", "wanted": timed}
    timed["override"]["until"] = None
    assert said()[one] == ("on", "on", "on", False)
    assert "as soon as Mycodo runs again" not in client.get("/system/update").text


@pytest.mark.parametrize(
    ("settings", "words"),
    [("yes", "The settings are changed"), ("no", "stay as they are"), ("maybe", "may be changed")],
)
def test_the_page_before_an_update_says_what_is_new_and_what_happens(client, updating, settings, words):
    updating.wrote("looked.json", **LOOKED | {"settings": settings})
    page = client.get("/system/update").text
    assert words in page and "pull/1800" in page and "10 to 40 seconds" in page and "is put back by itself" in page


def test_a_long_list_of_changes_is_folded(client, updating):
    updating.wrote("looked.json", **LOOKED | {"titles": [[number, f"Change {number}"] for number in range(30, 0, -1)]})
    before, _, folded = client.get("/system/update").text.partition("<summary>and 20 more</summary>")
    assert "Change 21 " in before and "Change 20 " not in before
    assert "Change 20 " in folded and "Change 1 " in folded and "too many to list" not in folded
    updating.wrote("looked.json", **LOOKED | {"cut": True})
    page = client.get("/system/update").text
    assert "too many to list" in page and f"compare/{RUNS}...{NEXT}" in page and "<details>" not in page


def test_an_update_begins_once_the_page_was_read(client, updating, caplog):
    assert client.get("/system/update").headers["location"] == "/system#updates"
    updating.wrote("looked.json", **LOOKED)
    unread = send(client, "/system/update", "/system/update", commit=NEXT)
    assert unread.status_code == 400 and "Tick the box" in unread.text and not updating.asked
    # Found since: the page it was read on was about another one
    stale = send(client, "/system/update", "/system/update", commit="c" * 40, read="true")
    assert stale.status_code == 409 and "a newer version since" in stale.text and not updating.asked
    with caplog.at_level(logging.INFO, "mycodo.web"):
        begun = send(client, "/system/update", "/system/update", commit=NEXT, read="true")
    assert begun.headers["location"] == "/system/updating" and updating.asked == [{"ask": "update", "commit": NEXT}]
    assert f"kyle updates Mycodo to commit {NEXT}" in caplog.text
    # The service says no: another one is being done
    updating.refuses = "Mycodo is being updated already"
    refused = send(client, "/system/update", "/system/update", commit=NEXT, read="true")
    assert refused.status_code == 503 and "being updated already" in refused.text


def test_the_page_follows_how_it_goes(client, updating):
    assert client.get("/system/updating").headers["location"] == "/system"
    updating.wrote("looked.json", **LOOKED)
    updating.going(log=["Building <it>"])
    page = client.get("/system/updating").text
    assert 'data-updating="/system/updating/state"' in page and "works as usual" in page
    assert "Building &lt;it&gt;" in page and 'aria-current="step">Building it' in page
    part = client.get("/system/updating/state").text
    assert 'data-state="running"' in part and "<html" not in part
    # The other pages lead there while it goes on
    assert client.get("/system/update").headers["location"] == "/system/updating"
    assert client.get("/system/back").headers["location"] == "/system/updating"
    system = client.get("/system").text
    assert "being updated" in system and "/system/look" not in system
    updating.going(step="starting")
    assert "until Mycodo has started again" in client.get("/system/updating/state").text
    # The computer was started again in the middle, before anything was changed
    updating.going(boot="another")
    page = client.get("/system/updating").text
    assert "nothing was changed" in page and "lost its power" in page and "data-updating=" not in page


def test_the_page_says_how_it_ended_and_what_no_longer_runs(client, updating):
    well, ill, off = (add_relays(client, name) for name in ("Well", "Ill", "Off now"))
    client.devices.update(off.id, enabled=False)
    client.daemon.states = {well.id: {"state": "running"}, ill.id: {"state": "error", "message": "No <answer>"}}
    ran = [well.id, ill.id, off.id, "deleted since"]
    updating.going(state="done", step="starting", ended="2026-12-29T10:01:00+00:00", ran=ran)
    page = client.get("/system/updating").text
    assert "Mycodo is updated" in page and f'href="/outputs/{ill.id}">Ill</a>' in page
    assert "No &lt;answer&gt;" in page and "Still starting" not in page
    assert "Well</a>" not in page and "Off now</a>" not in page
    updating.going(state="failed", step="starting", reason="It <didn't> start", went_back=True, ran=[], log=["a", "b"])
    page = client.get("/system/updating").text
    assert "the version from before it runs again" in page and "It &lt;didn&#39;t&gt; start" in page and "a\nb" in page
    updating.going(kind="back", state="done", step="starting", remark="The settings are those of before")
    page = client.get("/system/updating").text
    assert "The version before runs again" in page and "Getting the new version" not in page
    assert "The settings are those of before" in page


def test_a_device_that_is_still_starting_is_not_one_that_does_not_run(client, updating):
    """The page goes on asking, and says it when each runs again."""
    slow, later = (add_relays(client, name) for name in ("Slow", "Later"))
    updating.going(state="done", step="starting", ran=[slow.id, later.id])
    # The daemon hasn't come to the second yet
    client.daemon.states = {slow.id: {"state": "starting"}}
    page = client.get("/system/updating").text
    assert "Still starting" in page and "Slow</a>" in page and "Later</a>" in page
    assert "and don't now" not in page and "data-updating=" in page and "data-waiting" in page
    # One that failed may work at its next try
    client.daemon.states = {slow.id: {"state": "running"}, later.id: {"state": "error", "message": "No answer"}}
    part = client.get("/system/updating/state").text
    assert "Still starting" not in part and "No answer" in part and "data-waiting" in part
    client.daemon.states = {one.id: {"state": "running"} for one in (slow, later)}
    part = client.get("/system/updating/state").text
    assert "Every active device that ran before is running" in part and "data-waiting" not in part
    assert "data-updating=" not in client.get("/system/updating").text


def test_without_the_daemon_nothing_is_said_to_be_starting(client, updating):
    well = add_relays(client, "Well")
    updating.going(state="done", step="starting", ran=[well.id])
    client.daemon.up = False
    page = client.get("/system/updating").text
    assert "daemon isn't running" in page and "Still starting" not in page and "is running." not in page
    assert "data-updating=" in page and "data-waiting" in page
    # It answers, and has come to none yet
    client.daemon.up = True
    part = client.get("/system/updating/state").text
    assert "Still starting" in part and "daemon isn't running" not in part


def test_going_back_says_what_becomes_of_the_settings(client, updating, database, tmp_path, caplog):
    assert client.get("/system/back").headers["location"] == "/system#updates"
    before = Before(of="now", release="before", copy=None, at="2026-12-28T09:00:00+00:00")
    about = {"commit": "d" * 40, "committed": "2026-12-20T09:00:00Z"}
    updating.previous = (before, about)
    assert 'href="/system/back"' in client.get("/system").text
    page = client.get("/system/back").text
    assert "ddddddddd" in page and "Your settings stay as they are now" in page
    assert "those of the outputs do too" not in page
    updating.previous = (Before(of="now", release="before", copy="the copy", at=before.at), about)
    assert "can't be told" in client.get("/system/back").text
    with sqlite3.connect(tmp_path / "mycodo.db") as now, sqlite3.connect(tmp_path / "the copy") as copy:
        now.backup(copy)
    assert "Your settings stay as they are now" in client.get("/system/back").text
    with sqlite3.connect(tmp_path / "the copy") as copy:
        copy.execute("UPDATE alembic_version SET version_num = '0001'")
    copy.close()
    now.close()
    page = client.get("/system/back").text
    assert "everything you changed since is undone" in page and "those of the outputs do too" in page
    unread = send(client, "/system/back", "/system/back", release="before")
    assert unread.status_code == 400 and not updating.asked
    other = send(client, "/system/back", "/system/back", release="an older page's", read="true")
    assert other.status_code == 400 and not updating.asked
    with caplog.at_level(logging.INFO, "mycodo.web"):
        gone = send(client, "/system/back", "/system/back", release="before", read="true")
    assert gone.headers["location"] == "/system/updating" and updating.asked == [{"ask": "back"}]
    assert "kyle has Mycodo go back to release before" in caplog.text


def test_only_an_admin_can_update(client, updating):
    updating.wrote("looked.json", **LOOKED)
    updating.previous = (Before(of="now", release="before", copy=None, at="2026-12-28T09:00:00+00:00"), {})
    role = next(role for role in client.users.roles() if role.name == "Editor")
    client.users.add("edith", "correct horse", role.id)
    client.cookies.clear()
    page = client.get("/login")
    form = {"name": "edith", "password": "correct horse", "csrf": token(page)}
    assert client.post("/login", data=form).status_code == 303
    page = client.get("/system")
    assert "There's an update." in page.text and "An Admin can update" in page.text
    assert not any(address in page.text for address in ("/system/update", "/system/back", "/system/look"))
    # Nor can anyone else turn the statistics off
    assert "They're sent once a day." in page.text and 'action="/system/statistics"' not in page.text
    assert client.get("/system/statistics").status_code == 200
    csrf = token(client.get("/account"))
    for address in ("/system/update", "/system/back", "/system/look", "/system/look/daily", "/system/statistics"):
        form = {"csrf": csrf, "send": "true", "commit": NEXT, "read": "true", "release": "before", "daily": "true"}
        assert client.post(address, data=form).status_code == 403
    for address in ("/system/update", "/system/back"):
        assert client.get(address).status_code == 403
    # How it goes can be seen by who sees the System page
    updating.going()
    assert client.get("/system/updating").status_code == 200
    assert updating.asked == []


def test_a_form_from_another_site_does_nothing(client, updating):
    updating.wrote("looked.json", **LOOKED)
    for address in ("/system/update", "/system/back", "/system/look", "/system/look/daily"):
        assert client.post(address, data={"commit": NEXT, "read": "true"}).status_code == 403
    assert updating.asked == []


def test_a_setting_of_mycodos_own(client):
    settings = client.settings
    with pytest.raises(TypeError):
        settings.set(LOOK_FOR_UPDATES, "no")
    with pytest.raises(KeyError):
        settings.get("something else")
