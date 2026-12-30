"""What a user is told of, and when: one message for a problem, one when it's over, and never too many."""

import asyncio
import json
import threading
import time
from datetime import datetime, timedelta

import pytest

from mycodo.daemon.notifying import GATHER, GIVEN_UP, HOLD, HOUR, SETTLED, Notifier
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
    assert text.endswith("Another problem came and went, when there were too many messages to tell of it.")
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
    told.fails = NotSent("https://ntfy.sh can't be reached: no route")
    told.is_now(HEATER, "error", "Stuck")
    await told.after(GATHER + 1)
    assert told.notifier.state()["ntfy"]["error"].endswith("no route") and told.notifier.state()["ntfy"]["waiting"] == 1
    tries = []

    def count(way, settings, mail):
        tries.append(told.time)
        raise told.fails

    told.notifier._send = count
    await told.after(2 * HOUR, step=5)
    # Less and less often, and not by every message there is
    assert 6 <= len(tries) <= 8 and tries[-1] - tries[-2] >= 1800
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
        '{"problems": {"a": 1}, "queue": [{}], "sent": ["x"], "running": null, "ended": 0}',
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
    with pytest.raises(ModuleError, match="neither ntfy nor email"):
        told.notifier.send(dose, "x")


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
