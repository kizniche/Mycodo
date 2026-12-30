"""Telling users by a message what's wrong with a device, and sending what Actions want sent.

The daemon says of each device when it's in error and when it runs. What has lasted for as long as is set is told once,
and again when it's over. Everything that's due at one time goes into one message, since a broken network stops twenty
devices together.

A message is put in a queue, and its server is waited for in a thread, so no device ever waits for one. What can't be
sent is tried again for a day, less and less often. The queue and the problems that were told of are kept in a file, so
a restart neither loses a message nor forgets that a problem was told of.
"""

import asyncio
import json
import logging
import math
import os
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mycodo.daemon import sending
from mycodo.daemon.context import named_log
from mycodo.daemon.runner import ERROR, RUNNING, Status, in_words
from mycodo.daemon.sending import Mail, NotSent, SomeRefused
from mycodo.db import DeviceKind
from mycodo.module import ModuleError
from mycodo.services.notifications import EMAIL, NTFY, WAYS, NotificationService
from mycodo.text import addresses

logger = logging.getLogger(__name__)

# Seconds a device has to be all right before its problem is over: one that fails every other time has one problem
SETTLED = 60.0
# Seconds after the daemon's start before a problem is told of. After a power cut the network needs a moment.
HOLD = 60.0
# Seconds something that's due waits for what comes with it, and how much earlier than its time a problem is taken
# along with another that's due
GATHER, TAKEN_ALONG = 3.0, 60.0
# Seconds until a message that couldn't be sent is tried again, the last one for as long as it takes
AGAIN = (30.0, 60.0, 120.0, 300.0, 600.0, 1800.0, 3600.0)
# Seconds after which one that still couldn't be sent is given up
GIVEN_UP = 86400.0
# A message that's sent more than so many seconds late says when it's from
LATE = 300.0
HOUR = 3600.0
# Messages that wait at most, and devices named in one
QUEUE_MOST, LINES_MOST = 200, 20
# Seconds between looks while there's something to look after
TICK = 1.0
# Characters kept of what's wrong with a device, and of what an Action sends
WRONG_MOST, TEXT_MOST = 500, 20_000
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")

Send = Callable[[str, Mapping[str, Any], Mail], None]


@dataclass
class Problem:
    """A device that's in error, or was a moment ago. Times are the loop's."""

    message: str
    since: float
    # Since when it's been all right again
    right_since: float | None = None
    # When it was told of, or last reminded of
    told_at: float | None = None
    # Its time was over, and there were too many messages
    held_back: bool = False


@dataclass
class Over:
    name: str
    lasted: float


@dataclass(eq=False)
class Waiting:
    """A message that's to be sent one way."""

    way: str
    mail: Mail
    # When it was written, by the loop's clock
    at: float
    tries: int = 0
    next_at: float = 0.0
    # The ID and the name of the device whose Action wants it sent: how it went is a line of its log
    device: tuple[str, str] | None = None

    @property
    def log(self) -> "logging.Logger | logging.LoggerAdapter[logging.Logger]":
        return named_log(*self.device) if self.device else logger


@dataclass
class _Way:
    """How sending one way has gone lately."""

    last_sent: datetime | None = None
    error: str = ""
    failed_at: datetime | None = None
    # Its server can't be reached: nothing is tried before this
    not_before: float = 0.0
    fails: int = 0


@dataclass
class _Kept:
    """What the file holds, as it was read."""

    problems: dict[str, dict[str, Any]] = field(default_factory=dict)
    queue: list[dict[str, Any]] = field(default_factory=list)
    sent: list[float] = field(default_factory=list)
    running: str | None = None
    ended: float = 0.0


class Notifier:
    def __init__(
        self,
        settings: NotificationService,
        read: Callable[[Callable[[], Any]], Awaitable[Any]],
        status_of: Callable[[str], Status | None],
        clock_right: Callable[[], bool],
        file: Path | None = None,
        send: Send = sending.send,
        boot_id: Path = BOOT_ID,
        now: Callable[[], float] | None = None,
    ) -> None:
        """
        :param read: runs something that reads the database, in the thread that's for it
        :param status_of: how an active device is doing. None for one that isn't active
        :param file: what's kept over a restart
        :param now: seconds by a clock that's never set. None: the loop's
        """
        self._service, self._read = settings, read
        self._status_of, self._clock_right = status_of, clock_right
        self._file, self._send, self._boot_id = file, send, boot_id
        self._settings: dict[str, Any] = {}
        self._left_out: set[str] = set()
        # Each device's name and kind
        self._devices: dict[str, tuple[str, str]] = {}
        # Those whose settings are being taken up: not active for a moment
        self.reloading: Callable[[str], bool] = lambda device_id: False
        self._problems: dict[str, Problem] = {}
        self._overs: list[Over] = []
        # Problems that came and went while there were too many messages
        self._missed = 0
        self._queue: list[Waiting] = []
        self._ways = {way: _Way() for way in WAYS}
        # When messages were written in the last hour, about devices and by Actions
        self._sent: dict[str, deque[float]] = {"devices": deque(), "actions": deque()}
        self._gathers: float | None = None
        self._not_before = math.inf
        self._wake = asyncio.Event()
        self._to_send = {way: asyncio.Event() for way in WAYS}
        # When a daemon that ended unexpectedly was last told of, by the system's clock
        self._told_ended = 0.0
        self._tasks: list[asyncio.Task[None]] = []
        self._given_now = now
        # Nothing is known of devices before it has started
        self._started = False
        self._changed = False
        # The file is written in threads: one that comes late doesn't write what's older than what's there
        self._file_lock = threading.Lock()
        self._asked_to_write = self._written = 0

    # What the daemon tells it

    def _now(self) -> float:
        return self._given_now() if self._given_now is not None else asyncio.get_running_loop().time()

    async def start(self, last_alive: float | None = None) -> None:
        """Begin, before the first device starts."""
        await self.take_up(last_alive)
        self._tasks = [asyncio.create_task(self._look_after(), name="notifications")]
        self._tasks += [asyncio.create_task(self._send_all(way), name=f"notifications-{way}") for way in WAYS]

    async def take_up(self, last_alive: float | None = None) -> None:
        """Take up what the daemon before this one left.

        :param last_alive: when the daemon before this one was last seen running, by the system's clock
        """
        now = self._now()
        await self.settings_changed()
        self._started = True
        kept = await asyncio.to_thread(self._load)
        self._restore(kept, now)
        if kept.running is not None:
            self._ended_unexpectedly(kept.running, last_alive, now)
        self._changed = True
        await self.save(running=True)

    def devices_started(self) -> None:
        """Every device has been started: from now on one that isn't active isn't any more."""
        self._not_before = self._now() + HOLD
        self._wake.set()

    async def stop(self) -> None:
        """Keep what's under way. The first step of stopping: that the devices stop is no news."""
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._tasks:
            self._tasks = []
            self._changed = True
            await self.save(running=False)

    async def settings_changed(self) -> None:
        self._settings, self._left_out = await self._read(lambda: (self._service.values(), self._service.left_out()))
        for way in WAYS:
            # With other settings it's worth another try
            self._ways[way].not_before = 0.0
            if not self._settings[way]:
                self._ways[way] = _Way()
        for one in self._queue:
            one.next_at = 0.0
        if any(not self._settings[one.way] for one in self._queue):
            self._queue = [one for one in self._queue if self._settings[one.way]]
            self._changed = True
        self._wake.set()
        for event in self._to_send.values():
            event.set()

    def know(self, device_id: str, name: str, kind: str) -> None:
        self._devices[device_id] = (name, kind)

    def seen(self, device_id: str, status: Status) -> None:
        """How a device is doing now. On the loop, and often: nothing here waits."""
        if not self._started or self._devices.get(device_id, ("", ""))[1] == DeviceKind.ACTION:
            return
        problem = self._problems.get(device_id)
        if status.state == ERROR:
            message = status.message[:WRONG_MOST]
            if problem is None:
                self._problems[device_id] = Problem(message, self._now())
                self._wake.set()
            else:
                problem.message, problem.right_since = message, None
        elif status.state == RUNNING and problem is not None and problem.right_since is None:
            problem.right_since = self._now()

    # What there is to tell

    async def _look_after(self) -> None:
        while True:
            try:
                self.look()
                await self.save(running=True)
            except Exception:
                logger.exception("What's wrong with devices couldn't be looked at, trying again")
            self._wake.clear()
            timeout = TICK if self._problems or self._overs or self._changed else None
            try:
                async with asyncio.timeout(timeout):
                    await self._wake.wait()
            except TimeoutError:
                pass

    @property
    def _on(self) -> bool:
        return bool(self._settings["problems"]) and any(self._settings[way] for way in WAYS)

    def _due_after(self, device_id: str) -> float:
        output = self._devices.get(device_id, ("", ""))[1] == DeviceKind.OUTPUT
        return float(self._settings["after_outputs" if output else "after_others"] or 0.0)

    def look(self) -> None:
        """Write what's due now."""
        now = self._now()
        for device_id, problem in list(self._problems.items()):
            self._follow(device_id, problem, now)
        if not self._on:
            for problem in self._problems.values():
                # Told of once there's a way to
                problem.told_at, problem.held_back = None, False
            self._overs, self._missed, self._gathers = [], 0, None
            return
        if now < self._not_before:
            return
        open_ones = {
            device_id: problem
            for device_id, problem in self._problems.items()
            if problem.right_since is None and device_id not in self._left_out
        }
        due = {
            device_id: problem.since + self._due_after(device_id) - now
            for device_id, problem in open_ones.items()
            if problem.told_at is None
        }
        again = float(self._settings["remind"] or 0.0) * HOUR
        reminded = [
            device_id
            for device_id, problem in open_ones.items()
            if again and problem.told_at is not None and now >= problem.told_at + again
        ]
        if not (self._overs or reminded or any(left <= 0 for left in due.values())):
            self._gathers = None
            return
        if self._gathers is None:
            self._gathers = now + GATHER
        if now < self._gathers:
            return
        if not self._may_send("devices", now):
            for device_id, left in due.items():
                open_ones[device_id].held_back |= left <= 0
            return
        # One that comes a little later isn't worth a message of its own
        new = [one for one, left in due.items() if left <= min(TAKEN_ALONG, self._due_after(one) / 2)]
        for device_id in (*new, *reminded):
            open_ones[device_id].told_at = now
        self._tell(new, reminded, self._overs, now)
        self._overs, self._missed, self._gathers = [], 0, None

    def _follow(self, device_id: str, problem: Problem, now: float) -> None:
        """Whether it's over."""
        if now < self._not_before and self._status_of(device_id) is None:
            # Not started yet
            return
        if self.reloading(device_id):
            return
        status = self._status_of(device_id)
        if status is None:
            # Deactivated or deleted: whoever did that knows
            del self._problems[device_id]
            self._changed = True
            return
        if device_id in self._left_out:
            # Told of if it still has it once it isn't left out any more
            self._changed |= problem.told_at is not None
            problem.told_at, problem.held_back = None, False
        if status.state == RUNNING and problem.right_since is None:
            problem.right_since = now
        if problem.right_since is None or now < problem.right_since + SETTLED:
            return
        del self._problems[device_id]
        self._changed |= problem.told_at is not None
        if problem.told_at is not None and self._settings["over"]:
            self._overs.append(Over(self._name(device_id), problem.right_since - problem.since))
        elif problem.told_at is None and problem.held_back:
            self._missed += 1

    def _name(self, device_id: str) -> str:
        return self._devices.get(device_id, ("A device", ""))[0]

    def _may_send(self, what: str, now: float) -> bool:
        sent = self._sent[what]
        while sent and sent[0] <= now - HOUR:
            sent.popleft()
        return len(sent) < int(self._settings["most"] or 1)

    def _when(self, at: float, now: float) -> str:
        """A time as a message says it. Nothing while the system's clock isn't right."""
        if not self._clock_right():
            return ""
        today = datetime.now().astimezone()
        then = today - timedelta(seconds=now - at)
        return then.strftime("%H:%M" if then.date() == today.date() else "%Y-%m-%d %H:%M")

    def _tell(self, new: Sequence[str], reminded: Sequence[str], overs: Sequence[Over], now: float) -> None:
        wrong = [*new, *reminded]
        titles, plain, lines = [], [], []
        if wrong:
            still = "still " if not new else ""
            many = f"{len(wrong)} devices {still}have a problem"
            titles.append(f"{self._name(wrong[0])} {still}has a problem" if len(wrong) == 1 else many)
            plain.append(f"A device {still}has a problem" if len(wrong) == 1 else many)
        if overs:
            many = f"{len(overs)} are all right again" if wrong else f"{len(overs)} devices are all right again"
            one = overs[0].name if len(overs) == 1 else ""
            titles.append(f"{one} is all right again" if one else many)
            plain.append("A device is all right again" if one else many)
        for device_id in wrong:
            problem = self._problems[device_id]
            since = self._when(problem.since, now)
            message = problem.message or "It doesn't say why"
            if len(wrong) == 1 and not overs:
                lines.append(message + (f"\nSince {since}." if since else ""))
            else:
                lines.append(f"{self._name(device_id)}: {message}" + (f" (since {since})" if since else ""))
        for over in overs:
            name = "It" if len(overs) == 1 and not wrong else over.name
            lines.append(f"{name} had a problem for {in_words(over.lasted)}.")
        if len(lines) > LINES_MOST:
            lines = [*lines[:LINES_MOST], f"And {len(lines) - LINES_MOST} more."]
        if self._missed:
            what = "Another problem" if self._missed == 1 else f"{self._missed} other problems"
            lines.append(f"{what} came and went, when there were too many messages to tell of it.")
        output = any(self._devices.get(one, ("", ""))[1] == DeviceKind.OUTPUT for one in new)
        look = {"priority": 4 if output else 3, "tag": "warning" if wrong else "white_check_mark"}
        full = Mail(", ".join(titles), "\n".join(lines), **look)  # type: ignore[arg-type]
        short = Mail(", ".join(plain), "What it is, is on Mycodo's pages.", **look)  # type: ignore[arg-type]
        self._write("devices", now, full, short)

    def _write(self, what: str, now: float, full: Mail, short: Mail | None = None) -> None:
        """Queue a message about devices, one for each way that's set up."""
        self._sent[what].append(now)
        for way in WAYS:
            if self._settings[way]:
                hidden = way == NTFY and not self._settings["ntfy_details"] and short is not None
                self._put(Waiting(way, self._named(short if hidden and short else full), now))

    def _named(self, mail: Mail) -> Mail:
        name = self._settings["name"]
        return Mail(f"{name}: {mail.title}", mail.text, mail.priority, mail.tag, mail.to) if name else mail

    def _put(self, one: Waiting) -> None:
        self._queue.append(one)
        if len(self._queue) > QUEUE_MOST:
            left = self._queue.pop(0)
            logger.warning("A message is given up, since %s others wait: %s", QUEUE_MOST, left.mail.title)
        self._changed = True
        self._wake.set()
        self._to_send[one.way].set()

    def _ended_unexpectedly(self, boot: str, last: float | None, now: float) -> None:
        """The daemon before this one ended without stopping."""
        if not self._on or not self._may_send("devices", now):
            return
        if 0 <= time.time() - self._told_ended < HOUR:
            # It keeps ending: one message an hour says so
            return
        self._told_ended = time.time()
        title = "Mycodo ended unexpectedly"
        if boot and boot == self._this_boot():
            text = "It was started again. Its log says why, on the computer it runs on: journalctl -u mycodo-daemon"
        else:
            at = datetime.fromtimestamp(last).strftime("%Y-%m-%d %H:%M") if last else ""
            text = "The computer it runs on was started again without being shut down, as after a power cut." + (
                f" Mycodo was last running at {at}." if at else ""
            )
        self._write("devices", now, Mail(title, text, 4, "warning"))

    # What Actions want sent

    def send(
        self, device: tuple[str, str], text: str, title: str = "", by: Iterable[str] = (), to: Sequence[str] = ()
    ) -> str:
        """Queue a message of a device's, given by its ID and name. Returns a line that says how it's sent. Raises
        ModuleError when it isn't."""
        set_up = [way for way in WAYS if self._settings[way]]
        ways = list(dict.fromkeys(by)) or set_up
        for way in ways:
            if way not in WAYS:
                raise ModuleError(f"A message can be sent by {' or '.join(WAYS)}, not by {way}")
            if way not in set_up:
                raise ModuleError(f"Not sent: {_NAMES[way]} isn't set up on the Notifications page")
        if not ways:
            raise ModuleError("Not sent: neither ntfy nor email is set up on the Notifications page")
        try:
            others = tuple(addresses("\n".join(to)))
        except ValueError as error:
            raise ModuleError(f"Not sent: {error}") from None
        now = self._now()
        if not self._may_send("actions", now):
            most = self._settings["most"]
            raise ModuleError(f"Not sent: {most} messages in an hour is the most, as set on the Notifications page")
        self._sent["actions"].append(now)
        text, title = text[:TEXT_MOST], title.strip()[: sending.TITLE_MOST] or device[1]
        for way in ways:
            mail = Mail(title, text, to=others if way == EMAIL else ())
            self._put(Waiting(way, self._named(mail), now, device=device))
        return f"To be sent by {' and '.join(_NAMES[way] for way in ways)}"

    async def test(self, way: str) -> None:
        """Send one now, past the queue. Raises NotSent with what the server said."""
        await self.settings_changed()
        if way not in WAYS or not self._settings[way]:
            raise NotSent("It isn't set up")
        mail = self._named(Mail("A test", "This is a test from Mycodo. Messages arrive here.", tag="white_check_mark"))
        await self._in_a_thread(way, mail)
        self._went(way)

    # Sending

    async def _send_all(self, way: str) -> None:
        """Send what's to be sent one way, one after another."""
        while True:
            self._to_send[way].clear()
            try:
                await self.send_due(way)
            except Exception:
                logger.exception("Messages by %s couldn't be sent, trying again", _NAMES[way])
            if any(one.way == way for one in self._queue):
                await asyncio.sleep(TICK)
            else:
                await self._to_send[way].wait()

    async def send_due(self, way: str) -> None:
        """Send what's to be sent one way now."""
        how = self._ways[way]
        for one in [one for one in self._queue if one.way == way]:
            now = self._now()
            if now < how.not_before:
                return
            if now < one.next_at or one not in self._queue:
                continue
            log = one.log
            try:
                await self._in_a_thread(way, self._as_late(one, now))
            except SomeRefused as error:
                log.warning("%s", error)
                self._went(way)
            except NotSent as error:
                how.error, how.failed_at = str(error), datetime.now(UTC)
                one.tries += 1
                self._changed = True
                if now - one.at > GIVEN_UP:
                    log.error("A message is given up after a day (%s): %s", one.mail.title, error)
                    self._drop(one)
                    continue
                (log.warning if one.tries == 1 else log.debug)("Not sent yet, and tried again: %s", error)
                one.next_at = now + _wait(one.tries)
                if not error.reached:
                    how.fails += 1
                    how.not_before = now + (error.wait if error.wait is not None else _wait(how.fails))
                    return
                continue
            else:
                self._went(way)
                log.info("Sent by %s: %s", _NAMES[way], one.mail.title)
            self._drop(one)

    def _drop(self, one: Waiting) -> None:
        if one in self._queue:
            self._queue.remove(one)
        self._changed = True
        self._wake.set()

    def _went(self, way: str) -> None:
        self._ways[way] = _Way(last_sent=datetime.now(UTC))

    def _as_late(self, one: Waiting, now: float) -> Mail:
        """The message as it's sent now: one that waited says when it's from."""
        if now - one.at < LATE or not (from_then := self._when(one.at, now)):
            return one.mail
        return Mail(
            one.mail.title,
            f"{one.mail.text}\n\nThis is from {from_then}. It couldn't be sent before.",
            one.mail.priority,
            one.mail.tag,
            one.mail.to,
        )

    async def _in_a_thread(self, way: str, mail: Mail) -> None:
        """A thread that ends with the daemon: a server that doesn't answer doesn't hold up its stop."""
        loop, settings = asyncio.get_running_loop(), dict(self._settings)
        done: asyncio.Future[None] = loop.create_future()

        def finish(error: BaseException | None) -> None:
            if done.done():
                return
            if error is None:
                done.set_result(None)
            else:
                done.set_exception(error)

        def work() -> None:
            error: BaseException | None = None
            try:
                self._send(way, settings, mail)
            except (NotSent, SomeRefused) as wrong:
                error = wrong
            except Exception as wrong:
                logger.exception("A message couldn't be sent by %s", _NAMES[way])
                error = NotSent(f"{type(wrong).__name__}: {wrong}", reached=True)
            try:
                loop.call_soon_threadsafe(finish, error)
            except RuntimeError:
                # The daemon has stopped meanwhile: it's sent again by the next one
                return

        threading.Thread(target=work, name=f"send-{way}", daemon=True).start()
        await done

    def state(self) -> dict[str, Any]:
        """How sending goes, for the Notifications page."""
        return {
            way: {
                "last_sent": how.last_sent.isoformat() if how.last_sent else None,
                "error": how.error,
                "failed_at": how.failed_at.isoformat() if how.failed_at else None,
                "waiting": sum(one.way == way for one in self._queue),
            }
            for way, how in self._ways.items()
        }

    # What's kept over a restart. By the system's clock: the loop's begins again.

    def _this_boot(self) -> str:
        try:
            return self._boot_id.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return ""

    def _load(self) -> _Kept:
        if self._file is None:
            return _Kept()
        try:
            found = json.loads(self._file.read_text(encoding="utf-8"))
            return _Kept(
                dict(found["problems"]),
                list(found["queue"]),
                list(found["sent"]),
                found["running"],
                float(found["ended"]),
            )
        except FileNotFoundError:
            return _Kept()
        except (OSError, ValueError, KeyError, TypeError) as error:
            logger.warning("%s couldn't be read, so what was to be sent is lost: %s", self._file, error)
            return _Kept()

    def _restore(self, kept: _Kept, now: float) -> None:
        clock = time.time()
        self._told_ended = kept.ended

        def ago(at: Any) -> float:
            """When something was, by the loop's clock. Now, when the system's clock was wrong then or is."""
            return now - max(clock - float(at), 0.0) if self._clock_right() else now

        for device_id, one in kept.problems.items():
            try:
                told_at = ago(one["told_at"])
                self._problems[device_id] = Problem(str(one["message"]), min(ago(one["since"]), told_at), None, told_at)
            except (KeyError, TypeError, ValueError):
                continue
        for one in kept.queue:
            try:
                mail = Mail(**one["mail"] | {"to": tuple(one["mail"]["to"])})
                if one["way"] in WAYS and self._settings[one["way"]]:
                    device = tuple(one["device"]) if one["device"] else None
                    self._queue.append(Waiting(one["way"], mail, ago(one["at"]), device=device))
            except (KeyError, TypeError, ValueError):
                continue
        try:
            self._sent["devices"].extend(sorted(when for at in kept.sent if (when := ago(at)) > now - HOUR))
        except (TypeError, ValueError):
            self._sent["devices"].clear()

    async def save(self, running: bool) -> None:
        """Write the file, if there's something new to keep."""
        if self._file is None or not self._changed:
            return
        self._changed = False
        now, clock = self._now(), time.time()
        kept = {
            "running": self._this_boot() if running else None,
            "ended": self._told_ended,
            "problems": {
                device_id: {
                    "message": one.message,
                    "since": clock - (now - one.since),
                    "told_at": clock - (now - one.told_at),
                }
                for device_id, one in self._problems.items()
                if one.told_at is not None
            },
            "queue": [
                {
                    "way": one.way,
                    "mail": asdict(one.mail),
                    "at": clock - (now - one.at),
                    "device": one.device,
                }
                for one in self._queue
            ],
            "sent": [clock - (now - at) for at in self._sent["devices"]],
        }
        self._asked_to_write += 1
        try:
            await asyncio.to_thread(self._write_file, json.dumps(kept), self._asked_to_write)
        except OSError as error:
            logger.warning("%s couldn't be written: %s", self._file, error)

    def _write_file(self, text: str, number: int) -> None:
        assert self._file is not None
        with self._file_lock:
            if number < self._written:
                return
            self._written = number
            beside = self._file.with_name(self._file.name + ".new")
            with beside.open("w", encoding="utf-8") as file:
                file.write(text)
                file.flush()
                os.fsync(file.fileno())
            beside.replace(self._file)


_NAMES = {NTFY: "ntfy", EMAIL: "email"}


def _wait(tries: int) -> float:
    return AGAIN[min(tries, len(AGAIN)) - 1]
