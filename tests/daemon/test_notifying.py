"""What a user is told of, and when: one message for a problem, one when it's over, and never too many."""

import asyncio
import contextlib
import json
import random
import threading
import time
from datetime import datetime, timedelta

import pytest

from mycodo.daemon import notifying
from mycodo.daemon.notifying import GATHER, GIVEN_UP, HOLD, HOUR, NEEDED_MOST, SETTLED, STILL_MOST, Notifier
from mycodo.daemon.runner import Status
from mycodo.daemon.sending import NotSent, SomeRefused
from mycodo.module import ModuleError
from mycodo.services.notifications import NotificationService

pytestmark = pytest.mark.anyio

NTFY = {"ntfy": True, "ntfy_topic": "mycodo-abc"}
EMAIL = {
    "email": True,
    "email_to": "me@example.org",
    "email_server": "smtp.example.org",
    "email_user": "me@example.org",
}
PROBE, FAN, HEATER, DOSE = "probe", "fan", "heater", "dose"
# How many random sequences are tried
SEEDS = 12
KINDS = {PROBE: "input", FAN: "input", HEATER: "output", DOSE: "action"}


class Told:
    """A Notifier with a clock that the test moves, and what it sent."""

    def __init__(self, database, tmp_path):
        self.service = NotificationService(database)
        self.file, self.boot = tmp_path / "notifications.json", tmp_path / "boot_id"
        self.boot.write_text("this start\n")
        self.time = 1000.0
        self.statuses, self.reloading = {}, set()
        self.clock_right = True
        self.sent, self.fails = [], None
        self.notifier = None

    async def begin(self, last_alive=None):
        async def read(call):
            return call()

        self.notifier = Notifier(
            self.service,
            read,
            self.statuses.get,
            lambda: self.clock_right,
            self.file,
            self.send,
            self.boot,
            lambda: self.time,
        )
        self.notifier.reloading = self.reloading.__contains__
        for one, kind in KINDS.items():
            self.notifier.know(one, one.capitalize(), kind)
        await self.notifier.take_up(last_alive)
        self.notifier.devices_started()
        return self

    async def begun(self, **settings):
        """Set up, started, and past the time in which nothing is told of."""
        self.service.save({"problems": True} | (settings or NTFY))
        await self.begin()
        await self.after(HOLD)
        return self

    def send(self, way, settings, mail):
        if self.fails is not None:
            raise self.fails
        self.sent.append((way, mail))

    def is_now(self, device, state, message=""):
        self.statuses[device] = Status(state=state, message=message)
        self.notifier.seen(device, self.statuses[device])

    async def after(self, seconds, step=1.0):
        """So many seconds go by."""
        until = self.time + seconds
        while self.time < until:
            self.time = min(self.time + step, until)
            self.notifier.look()
            for way in ("ntfy", "email"):
                await self.notifier.send_due(way)

    async def again(self, stops=True, last_alive=None):
        """The daemon ends, and another one starts."""
        self.notifier._changed = True
        await self.notifier.save(running=not stops)
        await self.begin(last_alive)

    @property
    def titles(self):
        return [mail.title for _, mail in self.sent]


@pytest.fixture
def told(database, tmp_path):
    return Told(database, tmp_path)


async def test_an_input_is_told_of_once_it_has_lasted_and_once_its_over(told):
    await told.begun()
    told.is_now(PROBE, "error", "No probe at 0x76")
    await told.after(299)
    assert told.sent == []
    await told.after(GATHER + 1)
    (way, mail) = told.sent[0]
    assert way == "ntfy" and mail.title == "Probe has a problem" and mail.tag == "warning" and mail.priority == 3
    # A minute more or less, for the seconds in between, and with the day when that was yesterday
    since = [datetime.now() - timedelta(seconds=300 + GATHER) + timedelta(minutes=n) for n in (-1, 0, 1)]
    ways = {f"{at:%H:%M}" if at.date() == datetime.now().date() else f"{at:%Y-%m-%d %H:%M}" for at in since}
    assert mail.text in {f"No probe at 0x76\nSince {at}." for at in ways}
    # Not again for each measurement that fails
    for _ in range(60):
        told.is_now(PROBE, "error", "No probe at 0x76")
        await told.after(60, step=10)
    assert len(told.sent) == 1
    told.is_now(PROBE, "running")
    await told.after(SETTLED - 2)
    assert len(told.sent) == 1
    await told.after(GATHER + 3)
    assert told.titles[1:] == ["Probe is all right again"]
    assert told.sent[1][1].text == "It had a problem for 1 h 5 min." and told.sent[1][1].tag == "white_check_mark"


async def test_an_output_is_told_of_at_once(told):
    await told.begun()
    told.is_now(HEATER, "error", "The pin is taken")
    await told.after(GATHER + 1)
    assert told.titles == ["Heater has a problem"] and told.sent[0][1].priority == 4


async def test_what_passes_by_itself_isnt_told(told):
    await told.begun(**NTFY, after_others=120)
    told.is_now(PROBE, "error", "No answer")
    await told.after(100)
    told.is_now(PROBE, "running")
    await told.after(400)
    # And an Output's of a moment
    told.is_now(HEATER, "error", "No answer")
    told.is_now(HEATER, "running")
    await told.after(100)
    assert told.sent == [] and told.notifier._problems == {}


async def test_one_that_fails_every_other_time_has_one_problem(told):
    await told.begun()
    for _ in range(40):
        told.is_now(PROBE, "error", "No answer")
        await told.after(20)
        told.is_now(PROBE, "running")
        await told.after(20)
    assert told.titles == ["Probe has a problem"]
    await told.after(100)
    assert told.titles == ["Probe has a problem", "Probe is all right again"]


async def test_those_of_one_moment_are_one_message(told):
    await told.begun()
    told.is_now(PROBE, "error", "No network")
    await told.after(40)
    told.is_now(FAN, "error", "No network")
    await told.after(300)
    assert told.titles == ["2 devices have a problem"]
    first, second = told.sent[0][1].text.split("\n")
    assert first.startswith("Probe: No network (since ") and second.startswith("Fan: No network (since ")
    told.is_now(PROBE, "running")
    told.is_now(FAN, "running")
    await told.after(100)
    assert told.titles[1:] == ["2 devices are all right again"]
    # One is over as another begins
    told.is_now(PROBE, "error", "No network")
    await told.after(400)
    told.is_now(PROBE, "running")
    await told.after(SETTLED - 1)
    told.is_now(HEATER, "error", "Stuck")
    await told.after(10)
    assert told.titles[3:] == ["Heater has a problem, Probe is all right again"]
    assert "Heater: Stuck" in told.sent[3][1].text and "Probe had a problem for" in told.sent[3][1].text


async def test_reminders(told):
    await told.begun(**NTFY, remind=2)
    told.is_now(PROBE, "error", "No answer")
    await told.after(5 * HOUR, step=30)
    assert told.titles == ["Probe has a problem", "Probe still has a problem", "Probe still has a problem"]


async def test_only_what_the_user_wants_told(told):
    await told.begun(**NTFY, over=False)
    told.service.leave_out(FAN, True)
    await told.notifier.settings_changed()
    told.is_now(PROBE, "error", "No answer")
    told.is_now(FAN, "error", "No answer")
    told.is_now(DOSE, "error", "An Action's failure is a line of a log")
    await told.after(400)
    assert told.titles == ["Probe has a problem"]
    told.is_now(PROBE, "running")
    await told.after(200)
    assert len(told.sent) == 1
    # Not left out any more: it still has it
    told.service.leave_out(FAN, False)
    await told.notifier.settings_changed()
    await told.after(10)
    assert told.titles[1:] == ["Fan has a problem"]


async def test_nothing_is_told_until_its_switched_on(told):
    told.service.save(NTFY)
    await told.begin()
    told.is_now(PROBE, "error", "No answer")
    await told.after(1000)
    assert told.sent == []
    told.service.save({"problems": True})
    await told.notifier.settings_changed()
    await told.after(GATHER + 1)
    assert told.titles == ["Probe has a problem"]


async def test_a_device_that_a_user_stops_is_no_news(told):
    await told.begun()
    told.is_now(PROBE, "error", "No answer")
    await told.after(400)
    told.statuses.pop(PROBE)
    # Started again with other settings, it isn't active for a moment
    told.reloading.add(PROBE)
    await told.after(100)
    told.reloading.clear()
    told.is_now(PROBE, "error", "No answer")
    await told.after(400)
    assert told.titles == ["Probe has a problem"]
    # Deactivated
    told.statuses.pop(PROBE)
    await told.after(400)
    assert told.titles == ["Probe has a problem"] and told.notifier._problems == {}


async def test_no_more_messages_in_an_hour_than_is_set(told):
    await told.begun(**NTFY, most=3, after_others=0)
    for _ in range(2):
        told.is_now(PROBE, "error", "No answer")
        await told.after(100)
        told.is_now(PROBE, "running")
        await told.after(100)
    assert len(told.sent) == 3
    told.is_now(FAN, "error", "No answer")
    await told.after(100)
    told.is_now(FAN, "running")
    told.is_now(HEATER, "error", "Stuck")
    await told.after(100)
    assert len(told.sent) == 3
    await told.after(HOUR, step=10)
    title, text = told.sent[3][1].title, told.sent[3][1].text
    assert title == "Heater has a problem, Probe is all right again"
    assert text.endswith("Another problem came and went before you could be told.")
    assert len(told.sent) == 4


async def test_after_a_start_the_network_has_a_minute(told):
    told.service.save({"problems": True} | NTFY)
    await told.begin()
    told.is_now(HEATER, "error", "No network")
    await told.after(HOLD - 1)
    told.is_now(HEATER, "running")
    await told.after(200)
    assert told.sent == []


async def test_what_was_told_is_known_after_a_restart(told):
    await told.begun()
    told.is_now(PROBE, "error", "No answer")
    told.is_now(FAN, "error", "No answer")
    await told.after(400)
    assert len(told.sent) == 1
    told.statuses.clear()
    await told.again()
    # It runs while it's tried again, and is still wrong
    told.is_now(PROBE, "running")
    told.is_now(FAN, "running")
    await told.after(5)
    told.is_now(PROBE, "error", "No answer")
    await told.after(400)
    assert told.titles == ["2 devices have a problem", "Fan is all right again"]
    # What was deactivated meanwhile is no news
    told.statuses.clear()
    await told.again()
    await told.after(400)
    assert len(told.sent) == 2 and told.notifier._problems == {}


async def test_what_couldnt_be_sent_is_tried_again_and_says_when_its_from(told):
    await told.begun()
    told.fails = NotSent("https://ntfy.sh can't be reached: no route", away=True)
    told.is_now(HEATER, "error", "Stuck")
    await told.after(GATHER + 1)
    assert told.notifier.state()["ntfy"]["error"].endswith("no route") and told.notifier.state()["ntfy"]["waiting"] == 1
    tries = []

    def count(way, settings, mail):
        tries.append(told.time)
        raise told.fails

    told.notifier._send = count
    await told.after(2 * HOUR, step=5)
    # Less often after a while, but never so seldom that the network is back for long
    assert 24 <= len(tries) <= 28 and 295 <= tries[-1] - tries[-2] <= 310
    # Over a restart too
    told.fails = None
    await told.again()
    await told.after(1)
    (_, mail), state = told.sent[0], told.notifier.state()["ntfy"]
    assert mail.title == "Heater has a problem" and "It couldn't be sent before." in mail.text
    assert state["error"] == "" and state["waiting"] == 0 and state["last_sent"]


async def test_whats_still_not_sent_after_a_day_is_given_up(told):
    await told.begun()
    told.fails = NotSent("refused it (400)", reached=True)
    told.notifier.send((DOSE, "Dose"), "10 ml")
    await told.after(GIVEN_UP - HOUR, step=600)
    assert told.notifier.state()["ntfy"]["waiting"] == 1
    await told.after(3 * HOUR, step=600)
    assert told.notifier.state()["ntfy"]["waiting"] == 0


async def test_a_message_thats_refused_doesnt_hold_up_the_next(told):
    await told.begun()

    def picky(way, settings, mail):
        if mail.title == "Bad":
            raise NotSent("refused it (400)", reached=True)
        told.sent.append((way, mail))

    told.notifier._send = picky
    told.notifier.send((DOSE, "Dose"), "x", "Bad")
    told.notifier.send((DOSE, "Dose"), "x", "Good")
    await told.after(1)
    assert told.titles == ["Good"] and told.notifier.state()["ntfy"]["waiting"] == 1
    # Too many for the server: all of them wait as long as it says
    told.notifier._send = told.send
    told.fails = NotSent("(429)", wait=600.0)
    told.notifier.send((DOSE, "Dose"), "x", "Another")
    await told.after(1)
    told.fails = None
    await told.after(590, step=10)
    assert told.titles == ["Good"]
    await told.after(30)
    assert sorted(told.titles) == ["Another", "Bad", "Good"]


async def test_each_way_is_on_its_own(told):
    await told.begun(**NTFY, **EMAIL)

    def no_mail(way, settings, mail):
        if way == "email":
            raise NotSent("no route")
        told.sent.append((way, mail))

    told.notifier._send = no_mail
    told.is_now(HEATER, "error", "Stuck")
    await told.after(GATHER + 1)
    assert [way for way, _ in told.sent] == ["ntfy"] and told.notifier.state()["email"]["waiting"] == 1
    # Switched off, nothing waits for it any more
    told.service.save({"email": False})
    await told.notifier.settings_changed()
    assert told.notifier.state()["email"] == {"last_sent": None, "error": "", "failed_at": None, "waiting": 0}
    # One that got to some of its recipients isn't sent to them twice
    told.notifier._send = told.send
    told.fails = SomeRefused("refused two@example.org")
    told.notifier.send((DOSE, "Dose"), "x")
    await told.after(1)
    assert told.notifier.state()["ntfy"]["waiting"] == 0


async def test_without_details_ntfy_says_that_and_no_more(told):
    await told.begun(**NTFY, **EMAIL, ntfy_details=False, name="Greenhouse")
    told.is_now(HEATER, "error", "Stuck")
    await told.after(GATHER + 1)
    by = dict(told.sent)
    assert by["ntfy"].title == "Greenhouse: A device has a problem"
    assert "Heater" not in by["ntfy"].text and "Stuck" not in by["ntfy"].text
    assert by["email"].title == "Greenhouse: Heater has a problem" and "Stuck" in by["email"].text


async def test_while_the_clock_isnt_right_no_time_is_said(told):
    await told.begun()
    told.clock_right = False
    told.is_now(HEATER, "error", "Stuck")
    await told.after(GATHER + 1)
    assert told.sent[0][1].text == "Stuck"


async def test_a_daemon_that_ended_unexpectedly(told):
    await told.begun()
    await told.again(stops=False)
    await told.after(1)
    assert told.titles == ["Mycodo ended unexpectedly"] and "journalctl -u mycodo-daemon" in told.sent[0][1].text
    # One that keeps ending has one message for an hour
    for _ in range(5):
        await told.again(stops=False)
        await told.after(1)
    assert len(told.sent) == 1
    # Stopped as it should be
    kept = json.loads(told.file.read_text())
    told.file.write_text(json.dumps(kept | {"ended": 0}))
    await told.again()
    await told.after(1)
    assert len(told.sent) == 1


async def test_after_a_power_cut_it_says_when_it_last_ran(told):
    await told.begun()
    await told.notifier.save(running=True)
    told.boot.write_text("the next start\n")
    last = datetime(2026, 12, 24, 18, 5).timestamp()
    told.notifier._changed = False
    await told.begin(last_alive=last)
    await told.after(1)
    text = told.sent[0][1].text
    assert "as after a power cut. Mycodo was last running at 2026-12-24 18:05." in text


@pytest.mark.parametrize(
    "found",
    [
        "",
        "{",
        "[]",
        '{"problems": 3}',
        '{"problems": {"a": 1}, "queue": [{}], "sent": ["x"], "overs": [3], "missed": 0, "running": null, "ended": 0}',
        '{"problems": {}, "queue": [], "sent": [], "overs": [], "missed": 0, "running": null, "ended": %s}'
        % ("9" * 400),
        '{"problems": {"heater": {"message": "x", "since": -1e300, "told_at": 5}, "probe": {"message": "x", '
        '"told_at": 1e999}}, "queue": [], "sent": [1e999, NaN], "overs": [], "missed": 0, "running": null, '
        '"ended": NaN}',
    ],
)
async def test_a_file_that_cant_be_read_is_started_anew(told, found):
    told.file.write_text(found)
    await told.begun()
    told.is_now(HEATER, "error", "Stuck")
    await told.after(GATHER + 1)
    assert told.titles == ["Heater has a problem"]
    await told.notifier.save(running=True)
    assert HEATER in json.loads(told.file.read_text())["problems"]


async def test_a_clock_that_was_wrong_doesnt_make_a_message_a_day_late(told, monkeypatch):
    await told.begun()
    told.fails = NotSent("no route")
    told.is_now(HEATER, "error", "Stuck")
    await told.after(GATHER + 1)
    now = time.time()
    told.notifier._changed = True
    await told.notifier.save(running=False)
    # The one before had 1970, or this one has
    monkeypatch.setattr(time, "time", lambda: now - 1e9)
    told.fails = None
    await told.begin()
    await told.after(1)
    assert told.titles == ["Heater has a problem"]


async def test_what_an_action_sends(told):
    await told.begun(**NTFY, **EMAIL, most=3)
    dose = (DOSE, "Dose")
    assert told.notifier.send(dose, "10 ml") == "To be sent by ntfy and email"
    assert told.notifier.send(dose, "10 ml", "Dosed", ["email"], ["two@example.org"]) == "To be sent by email"
    await told.after(1)
    assert sorted((way, mail.title, mail.to) for way, mail in told.sent) == [
        ("email", "Dose", ()),
        ("email", "Dosed", ("two@example.org",)),
        ("ntfy", "Dose", ()),
    ]
    with pytest.raises(ModuleError, match="not by pigeon"):
        told.notifier.send(dose, "x", by=["pigeon"])
    with pytest.raises(ModuleError, match="isn't an email address"):
        told.notifier.send(dose, "x", to=["two@example.org\r\nBcc: x"])
    told.notifier.send(dose, "x")
    with pytest.raises(ModuleError, match="3 messages in an hour is the most"):
        told.notifier.send(dose, "x")
    # A problem still has room
    told.is_now(HEATER, "error", "Stuck")
    await told.after(GATHER + 1)
    assert "Heater has a problem" in told.titles
    told.service.save({"email": False})
    await told.notifier.settings_changed()
    with pytest.raises(ModuleError, match="email isn't set up on the Notifications page"):
        told.notifier.send(dose, "x", by=["email"])
    told.service.save({"ntfy": False})
    await told.notifier.settings_changed()
    # By all that's set up, which is nothing: it's said, and it's no error of the device
    assert told.notifier.send(dose, "x").startswith("Not sent: neither ntfy nor email is set up")


async def test_whats_to_do_is_counted_apart_and_opens_its_page(told):
    await told.begun(**NTFY, most=1, address="https://192.168.1.20/")
    brew = ("f1", "Brew")
    told.notifier.send(brew, "Begun")
    with pytest.raises(ModuleError, match="1 messages in an hour is the most"):
        told.notifier.send(brew, "x")
    told.notifier.send(("a1", "Tell me"), "Add the hops", needed="now", page="f1")
    told.notifier.send(brew, "Soon: hops", needed="soon")
    await told.after(1)
    page = "https://192.168.1.20/devices/f1"
    assert [(mail.text, mail.priority, mail.link) for _, mail in told.sent] == [
        ("Begun", 3, page),
        ("Add the hops", 4, page),
        ("Soon: hops", 3, page),
    ]
    # What's told of again leaves room for what comes for the first time
    for _ in range(STILL_MOST - 2):
        told.notifier.send(brew, "x", needed="still")
    with pytest.raises(ModuleError, match=f"after {STILL_MOST} messages in an hour about what's to do, nothing"):
        told.notifier.send(brew, "x", needed="still")
    for _ in range(NEEDED_MOST - STILL_MOST):
        told.notifier.send(brew, "x", needed="now")
    with pytest.raises(ModuleError, match=f"{NEEDED_MOST} messages in an hour about what's to do is the most"):
        told.notifier.send(brew, "x", needed="now")
    # One about a device opens that device's page
    told.is_now(HEATER, "error", "Stuck")
    await told.after(GATHER + 1)
    assert told.sent[-1][1].link == f"https://192.168.1.20/devices/{HEATER}"


async def test_a_queue_that_only_grows_drops_its_oldest(told):
    await told.begun(**NTFY, most=100)
    told.fails = NotSent("no route")
    for number in range(100):
        told.notifier.send((DOSE, "Dose"), str(number))
    told.time += HOUR
    for number in range(100, 200):
        told.notifier.send((DOSE, "Dose"), str(number))
    told.time += HOUR
    told.notifier.send((DOSE, "Dose"), "200")
    assert told.notifier.state()["ntfy"]["waiting"] == 200 and told.notifier._queue[0].mail.text == "1"


async def test_a_test_says_what_went_wrong(told):
    told.service.save(NTFY)
    await told.begin()
    await told.notifier.test("ntfy")
    assert told.titles == ["A test"] and told.notifier.state()["ntfy"]["last_sent"]
    told.fails = NotSent("no route")
    with pytest.raises(NotSent, match="no route"):
        await told.notifier.test("ntfy")
    told.fails = ValueError("a mistake")
    with pytest.raises(NotSent, match="ValueError: a mistake"):
        await told.notifier.test("ntfy")
    with pytest.raises(NotSent, match="isn't set up"):
        await told.notifier.test("email")


async def test_a_server_that_doesnt_answer_doesnt_hold_up_the_stop(told):
    told.service.save({"problems": True} | NTFY)
    let_go = threading.Event()
    await told.begin()
    told.notifier._send = lambda way, settings, mail: let_go.wait(10)
    await told.notifier.start()
    try:
        told.notifier.send((DOSE, "Dose"), "10 ml")
        await asyncio.sleep(0.1)
        began = time.monotonic()
        await told.notifier.stop()
        assert time.monotonic() - began < 2
        # It's sent by the next one
        kept = json.loads(told.file.read_text())
        assert kept["queue"][-1]["mail"]["text"] == "10 ml" and kept["running"] is None
    finally:
        let_go.set()


async def test_once_the_network_is_back_whats_wrong_doesnt_wait_for_long(told):
    await told.begun()
    told.fails = NotSent("no route", away=True)
    told.is_now(PROBE, "error", "No answer")
    await told.after(8 * HOUR, step=5)
    told.fails = None
    told.is_now(HEATER, "error", "Stuck")
    await told.after(310)
    assert "Heater has a problem" in told.titles
    # One that refuses the login isn't asked that often
    told.fails, tries = NotSent("refused the user or the password"), []
    told.notifier._send = lambda way, settings, mail: (tries.append(told.time), told.send(way, settings, mail))
    told.notifier.send((DOSE, "Dose"), "10 ml")
    await told.after(8 * HOUR, step=5)
    assert 8 <= len(tries) < 16


async def test_a_problem_whose_message_is_given_up_is_told_of_anew(told):
    """The network is away for more than a day, and the heater is still stuck once it's back."""
    await told.begun(**NTFY, **EMAIL)
    told.fails = NotSent("no route", away=True)
    told.is_now(HEATER, "error", "Stuck")
    await told.after(27 * HOUR, step=30)
    assert told.sent == []
    told.fails = None
    await told.after(400, step=5)
    assert sorted(told.sent, key=lambda one: one[0])[0][0] == "email"
    assert told.titles == ["Heater has a problem"] * 2
    told.is_now(HEATER, "running")
    await told.after(200)
    assert told.titles[2:] == ["Heater is all right again"] * 2


async def test_one_that_was_over_before_it_could_be_told_is_said_with_the_next(told):
    await told.begun()
    told.fails = NotSent("no route", away=True)
    told.is_now(HEATER, "error", "Stuck")
    await told.after(10)
    # Given up, and over before there's another message about it
    told.notifier._give_up(told.notifier._queue[0])
    told.is_now(HEATER, "running")
    await told.after(SETTLED + 1)
    told.fails = None
    await told.again()
    await told.after(HOLD)
    told.is_now(PROBE, "error", "No answer")
    await told.after(400)
    assert told.sent[-1][1].text.endswith("Another problem came and went before you could be told.")


async def test_the_other_way_sent_it(told):
    """What one way has sent isn't told of anew because the other way gave it up."""
    await told.begun(**NTFY, **EMAIL)

    def no_mail(way, settings, mail):
        if way == "email":
            raise NotSent("no route", away=True)
        told.sent.append((way, mail))

    told.notifier._send = no_mail
    told.is_now(HEATER, "error", "Stuck")
    await told.after(GATHER + 1)
    # Known over a restart too
    told.send = no_mail
    await told.again()
    told.is_now(HEATER, "error", "Stuck")
    await told.after(27 * HOUR, step=30)
    assert told.titles == ["Heater has a problem"] and told.notifier.state()["email"]["waiting"] == 0


async def test_what_actions_send_doesnt_push_out_whats_wrong(told):
    await told.begun(**NTFY, **EMAIL)
    told.fails = NotSent("no route", away=True)
    told.is_now(HEATER, "error", "Stuck")
    await told.after(10)
    for hour in range(12):
        for number in range(10):
            told.notifier.send((DOSE, "Dose"), f"{hour}.{number}")
        await told.after(HOUR + 1, step=60)
    assert len(told.notifier._queue) == 200
    told.fails = None
    await told.after(400, step=5)
    assert told.titles.count("Heater has a problem") == 2


async def test_what_a_server_refuses_for_good_is_tried_three_times(told):
    await told.begun(**EMAIL)
    tries = []

    def refuse(way, settings, mail):
        tries.append(mail.title)
        raise NotSent("refused me@example.org: 550", final=True)

    told.notifier._send = refuse
    told.notifier.send((DOSE, "Dose"), "10 ml")
    told.is_now(HEATER, "error", "Stuck")
    await told.after(HOUR, step=5)
    assert sorted(tries) == ["Dose"] * 3 + ["Heater has a problem"] * 3
    # The problem isn't told of again and again either: a day later, or once the settings are changed
    await told.after(20 * HOUR, step=30)
    assert len(tries) == 6
    told.notifier._send = told.send
    await told.notifier.settings_changed()
    await told.after(10)
    assert told.titles == ["Heater has a problem"]


async def test_what_may_have_been_sent_is_sent_three_times_at_most(told, caplog):
    await told.begun(**EMAIL)
    told.is_now(HEATER, "error", "Stuck")
    sent = []

    def unsure(way, settings, mail):
        sent.append(mail.title)
        raise NotSent("got it from me@example.org and didn't say whether it's sent", unsure=True)

    told.notifier._send = unsure
    await told.after(30 * HOUR, step=30)
    assert sent == ["Heater has a problem"] * 3 and told.notifier.state()["email"]["waiting"] == 0
    assert "It isn't known whether a message was sent" in caplog.text and "me@example.org" not in caplog.text


async def test_what_follows_within_a_minute_is_told_together(told):
    """Plugs that notice one after another that the network is gone."""
    await told.begun()
    for number in range(12):
        told.notifier.know(f"plug{number}", f"Plug {number}", "output")
    for number in range(12):
        told.is_now(f"plug{number}", "error", "No network")
        await told.after(5)
    await told.after(60)
    assert told.titles == ["Plug 0 has a problem", "11 devices have a problem"]


async def test_an_unexpected_end_is_told_whatever_the_limit_is(told):
    await told.begun(**NTFY, most=1, after_others=0)
    told.is_now(PROBE, "error", "No answer")
    await told.after(100)
    await told.again(stops=False)
    await told.after(1)
    assert told.titles == ["Probe has a problem", "Mycodo ended unexpectedly"]


async def test_messages_from_an_unknown_time_ago_dont_count(told):
    """After a power cut, before the clock is right: what was sent can have been weeks ago."""
    await told.begun(**NTFY, most=1, after_others=0)
    told.is_now(PROBE, "error", "No answer")
    await told.after(100)
    told.clock_right = False
    await told.again()
    told.is_now(PROBE, "error", "No answer")
    told.is_now(HEATER, "error", "Stuck")
    await told.after(100)
    assert told.titles == ["Probe has a problem", "Heater has a problem"]


async def test_that_its_over_isnt_lost_at_a_restart(told):
    await told.begun(**NTFY, most=1, after_others=0)
    told.is_now(PROBE, "error", "No answer")
    await told.after(100)
    told.is_now(PROBE, "running")
    await told.after(SETTLED + 10)
    assert len(told.sent) == 1
    await told.again()
    await told.after(HOUR, step=10)
    assert told.titles == ["Probe has a problem", "Probe is all right again"]


async def test_whats_sent_while_the_devices_stop_is_kept(told):
    told.service.save({"problems": True} | NTFY)
    told.fails = NotSent("no route", away=True)
    await told.begin()
    await told.notifier.start()
    told.notifier.close()
    # A device that stops is no news, and what its module sends is
    told.is_now(PROBE, "error", "Stopped in the middle")
    assert told.notifier.send((DOSE, "Dose"), "emptied") == "To be sent by ntfy" and told.notifier._problems == {}
    await told.notifier.stop()
    kept = json.loads(told.file.read_text())
    assert [one["mail"]["text"] for one in kept["queue"]] == ["emptied"] and kept["running"] is None


async def test_a_test_doesnt_wait_forever(told, monkeypatch):
    monkeypatch.setattr(notifying, "TEST_TIMEOUT", 0.1)
    told.service.save(NTFY)
    await told.begin()
    let_go = threading.Event()
    told.notifier._send = lambda way, settings, mail: let_go.wait(10)
    try:
        with pytest.raises(NotSent, match="The test can still arrive"):
            await told.notifier.test("ntfy")
    finally:
        let_go.set()


async def test_the_page_says_what_went_wrong_last(told):
    await told.begun()

    def picky(way, settings, mail):
        if mail.title == "Bad":
            raise NotSent("no route", away=True)
        told.sent.append((way, mail))

    told.notifier._send = picky
    told.notifier.send((DOSE, "Dose"), "x", "Good")
    told.notifier.send((DOSE, "Dose"), "x", "Bad")
    await told.after(1)
    state = told.notifier.state()["ntfy"]
    assert state["error"] == "no route" and state["waiting"] == 1 and state["last_sent"]


@pytest.mark.parametrize("restarts", [False, True])
async def test_what_waits_for_a_way_thats_switched_off_is_told_by_the_other(told, restarts):
    """ntfy doesn't work, so the user switches it off and email on."""
    await told.begun()
    told.is_now(PROBE, "error", "No answer")
    await told.after(400)
    told.sent.clear()
    told.fails = NotSent("no route", away=True)
    await told.again(stops=False)
    told.is_now(PROBE, "running")
    told.is_now(HEATER, "error", "Stuck")
    await told.after(HOLD + 100)
    assert len(told.notifier._queue) == 2
    told.service.save({"ntfy": False} | EMAIL)
    if restarts:
        await told.again()
        told.is_now(HEATER, "error", "Stuck")
    else:
        await told.notifier.settings_changed()
    told.fails = None
    await told.after(200)
    assert {way for way, _ in told.sent} == {"email"}
    assert told.titles == ["Mycodo ended unexpectedly", "Heater has a problem, Probe is all right again"]


async def test_a_server_that_hangs_has_time_to_recover(told):
    await told.begun()
    told.fails = NotSent("got it and didn't say whether it's sent", unsure=True)
    told.is_now(HEATER, "error", "Stuck")
    await told.after(500)
    told.fails = None
    await told.after(200)
    assert told.titles == ["Heater has a problem"]


async def test_that_its_over_isnt_lost_with_its_message(told):
    await told.begun()
    told.is_now(HEATER, "error", "Stuck")
    await told.after(100)
    told.fails = NotSent("no route", away=True)
    told.is_now(HEATER, "running")
    await told.after(26 * HOUR, step=30)
    told.fails = None
    await told.after(400, step=5)
    assert told.titles == ["Heater has a problem", "Heater is all right again"]


async def test_that_its_over_is_told_though_it_failed_again_meanwhile(told):
    """Nothing gets through after the first message, whatever happens. In the end it's all right."""
    await told.begun()
    told.is_now(HEATER, "error", "Stuck")
    await told.after(100)
    told.fails = NotSent("550 no such user", final=True)
    for state in ("running", "error", "running"):
        told.is_now(HEATER, state, "Stuck")
        await told.after(500)
    told.fails = None
    await told.after(25 * HOUR, step=30)
    assert told.titles == ["Heater has a problem", "Heater is all right again"]


async def test_a_reminder_isnt_added_to_one_that_waits(told):
    await told.begun(**NTFY, remind=5)
    told.fails = NotSent("no route", away=True)
    told.is_now(HEATER, "error", "Stuck")
    await told.after(16 * HOUR, step=30)
    assert len(told.notifier._queue) == 1
    told.fails = None
    await told.after(400)
    assert told.titles[0] == "Heater has a problem"


async def test_that_mycodo_ended_is_told_however_long_it_takes(told):
    await told.begun()
    told.fails = NotSent("no route", away=True)
    await told.again(stops=False)
    await told.after(30 * HOUR, step=30)
    # It ended once more: the newest is what's told
    kept = json.loads(told.file.read_text()) if told.file.exists() else {}
    told.notifier._told_ended = 0.0
    await told.again(stops=False)
    assert kept and [one.about.ended for one in told.notifier._queue] == [True]
    told.fails = None
    await told.after(10)
    assert told.titles == ["Mycodo ended unexpectedly"]


@pytest.mark.parametrize("settings_put_right", [False, True])
async def test_that_mycodo_ended_isnt_lost_when_its_refused(told, settings_put_right):
    await told.begun()
    told.fails = NotSent("550 no such user", final=True)
    await told.again(stops=False)
    await told.after(1000)
    told.fails = None
    assert not told.sent
    if settings_put_right:
        await told.notifier.settings_changed()
        await told.after(5)
    else:
        await told.after(25 * HOUR, step=30)
    assert told.titles == ["Mycodo ended unexpectedly"] and not told.notifier._queue


async def test_one_that_may_have_been_sent_is_tried_once_another_is_sent(told):
    """The third try comes an hour after the second. The server answers long before that."""
    await told.begun()
    told.fails = NotSent("got it and didn't say whether it's sent", unsure=True)
    told.is_now(HEATER, "error", "Stuck")
    await told.after(700)
    assert told.notifier._queue[0].refused == 2
    told.fails = None
    await told.after(100)
    assert not told.sent
    told.is_now(FAN, "error", "No answer")
    await told.after(320)
    assert told.titles == ["Fan has a problem", "Heater has a problem"]


async def test_whats_told_of_a_device_arrives_in_order(told):
    """A server that takes a message only later: the one after it waits, and another device's doesn't."""
    await told.begun()

    def later(way, settings, mail):
        if mail.title == "Heater has a problem" and told.time < until:
            raise NotSent("451 try later", reached=True)
        told.sent.append((way, mail))

    until, told.notifier._send = told.time + 500, later
    told.is_now(HEATER, "error", "Stuck")
    await told.after(10)
    told.is_now(HEATER, "running")
    await told.after(100)
    told.is_now(FAN, "error", "No answer")
    await told.after(380)
    assert told.titles == ["Fan has a problem"]
    await told.after(700)
    assert told.titles == ["Fan has a problem", "Heater has a problem", "Heater is all right again"]


async def test_the_file_isnt_written_before_it_was_read(told, monkeypatch):
    await told.begun()
    told.fails = NotSent("no route", away=True)
    told.is_now(HEATER, "error", "Stuck")
    await told.after(10)
    told.notifier._changed = True
    await told.notifier.save(running=False)
    before = told.file.read_text()

    def broken(self):
        raise RuntimeError("the settings can't be read")

    with monkeypatch.context() as patched:
        patched.setattr(NotificationService, "values", broken)
        with pytest.raises(RuntimeError):
            await told.begin()
        told.notifier._changed = True
        await told.notifier.save(running=False)
    assert told.file.read_text() == before


def as_told(sent):
    """What someone who reads the messages in order believes of each device in the end."""
    believes = {}
    for _, mail in sent:
        lines = mail.text.split("\n")
        for one in (PROBE, FAN, HEATER):
            name = one.capitalize()
            if f"{name} is all right again" in mail.title or any(x.startswith(f"{name} had a problem") for x in lines):
                believes[one] = "running"
            wrong = (f"{name} has a problem", f"{name} still has a problem")
            if any(one in mail.title for one in wrong) or any(line.startswith(f"{name}: ") for line in lines):
                believes[one] = "error"
    return believes


@pytest.mark.parametrize("seed", range(SEEDS))
async def test_whatever_happens_the_user_knows_how_each_device_is(told, seed):
    dice = random.Random(seed)
    ways = [NTFY | {"email": False}, EMAIL | {"ntfy": False}, NTFY | EMAIL]
    await told.begun(**dice.choice(ways), most=dice.choice([3, 10, 100]), remind=dice.choice([None, 5]))
    state = dict.fromkeys((PROBE, FAN, HEATER), "running")
    for one in state:
        told.is_now(one, "running")
    did = []
    for _ in range(25):
        what = dice.choice(["device"] * 4 + ["network"] * 2 + ["restart", "crash", "actions", "ways", "wait"])
        one = dice.choice(list(state))
        if what == "device":
            state[one] = dice.choice(["error", "running"])
            told.is_now(one, state[one], "Wrong")
        elif what == "network":
            told.fails = dice.choice(
                [None, NotSent("no route", away=True), NotSent("451", reached=True), NotSent("550", final=True)]
            )
        elif what in ("restart", "crash"):
            told.statuses.clear()
            await told.again(stops=what == "restart")
            for each, how in state.items():
                told.is_now(each, how, "Wrong")
        elif what == "actions":
            with contextlib.suppress(ModuleError):
                for number in range(50):
                    told.notifier.send((DOSE, "Dose"), str(number))
        elif what == "ways":
            told.service.save(dice.choice(ways))
            await told.notifier.settings_changed()
        did.append((what, one, state[one]))
        await told.after(dice.choice([5, 100, 400, HOUR, 10 * HOUR, 30 * HOUR]), step=20)
    told.fails = None
    await told.after(27 * HOUR, step=20)
    assert dict.fromkeys(state, "running") | as_told(told.sent) == state, did
