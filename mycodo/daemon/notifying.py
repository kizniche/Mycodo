"""Telling users by a message what's wrong with a device, and sending what Actions want sent.

The daemon says of each device when it's in error and when it runs. What has lasted for as long as is set is told once,
and again when it's over. Everything that's due at one time goes into one message, since a broken network stops twenty
devices together.

A message is put in a queue, and its server is waited for in a thread, so no device ever waits for one. What can't be
sent is tried again for a day. The queue and the problems that were told of are kept in a file, so a restart neither
loses a message nor forgets that a problem was told of. A problem whose message was given up is told of anew.

Nothing here may hold up the daemon: the file is read and written in threads of their own, and what goes wrong with it
is a line of the log.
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
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

from mycodo.daemon import sending
from mycodo.daemon.calling import in_a_thread
from mycodo.daemon.context import named_log
from mycodo.daemon.runner import ERROR, RUNNING, Status, in_words
from mycodo.daemon.sending import Mail, NotSent, SomeRefused, without_addresses
from mycodo.db import DeviceKind
from mycodo.module import ModuleError
from mycodo.services.notifications import EMAIL, NTFY, UNSET, WAYS, NotificationService
from mycodo.text import NOT_SENT, addresses

logger = logging.getLogger(__name__)

# Seconds a device has to be all right before its problem is over: one that fails every other time has one problem
SETTLED = 60.0
# Seconds after the daemon's start before a problem is told of. After a power cut the network needs a moment.
HOLD = 60.0
# Seconds something that's due waits for what comes with it, and how much earlier than its time a problem is taken
# along with another that's due
GATHER, TAKEN_ALONG = 3.0, 60.0
# Seconds between two messages about devices: what comes soon after the first is told together
TOGETHER = 60.0
# Seconds until a message that couldn't be sent is tried again, the last one for as long as it takes
AGAIN = (30.0, 60.0, 120.0, 300.0, 600.0, 1800.0, 3600.0)
# The most while nobody answers: once the network is back, what's wrong shouldn't wait for long
AWAY_MOST = 300.0
# Seconds after which one that still couldn't be sent is given up, and how often one is tried that a server refuses
# for good, or that it may have sent
GIVEN_UP, FEW = 86400.0, 3
# Seconds before the second and the third try of one that may have been sent: a server that hangs has time to recover
UNSURE_AGAIN = (600.0, 3600.0)
# A message that's sent more than so many seconds late says when it's from
LATE = 300.0
HOUR = 3600.0
# Messages about what somebody has to do, which are counted apart, and how many of them are sent in an hour at most
NEEDED, NEEDED_MOST = "needed", 60
# Once there were so many, what was told of before isn't any more: what comes for the first time still is
STILL_MOST = 40
# Messages that wait at most, and devices named in one
QUEUE_MOST, LINES_MOST = 200, 20
# Seconds between looks while there's something to look after
TICK = 1.0
# Characters kept of what's wrong with a device, and of what an Action sends
WRONG_MOST, TEXT_MOST = 500, 20_000
# Seconds the file is waited for at the start and at the end, and a server for a test
FILE_TIMEOUT, TEST_TIMEOUT = 10.0, 60.0
# Seconds something can have been ago, as the file says it
AGO_MOST = 366 * 86400.0
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")

Send = Callable[[str, Mapping[str, Any], Mail], None]
T = TypeVar("T")


@dataclass
class Problem:
    """A device that's in error, or was a moment ago. Times are the loop's."""

    message: str
    since: float
    # Since when it's been all right again
    right_since: float | None = None
    # When it was told of, or last reminded of
    told_at: float | None = None
    # A message about it was sent, also if a later one is given up: that it's over is news then
    known: bool = False
    # Its time was over, and it couldn't be told of
    held_back: bool = False
    # Not told of again before this: its message was refused for good
    not_before: float = 0.0


@dataclass(eq=False)
class Over:
    """That a device is all right again, after a problem the user was told of."""

    device: str
    name: str
    lasted: float
    # Not told of before this: its message was refused for good
    not_before: float = 0.0


@dataclass(eq=False)
class About:
    """What a message tells of, the same for each way it's sent."""

    # The IDs of the devices that have a problem
    devices: tuple[str, ...] = ()
    overs: tuple[Over, ...] = ()
    # That Mycodo itself ended unexpectedly
    ended: bool = False
    # One of the ways has sent it
    sent: bool = False

    @property
    def all_devices(self) -> set[str]:
        return {*self.devices, *(over.device for over in self.overs)}


@dataclass(eq=False)
class Waiting:
    """A message that's to be sent one way."""

    way: str
    mail: Mail
    # When it was written, by the loop's clock
    at: float
    about: About = field(default_factory=About)
    tries: int = 0
    # How often it was refused for good, or may have been sent
    refused: int = 0
    # The last try may have sent it
    unsure: bool = False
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
    overs: list[dict[str, Any]] = field(default_factory=list)
    missed: int = 0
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
        self._settings: Mapping[str, Any] = UNSET
        self._left_out: set[str] = set()
        # Each device's name and kind
        self._devices: dict[str, tuple[str, str]] = {}
        # Those whose settings are being taken up: not active for a moment
        self.reloading: Callable[[str], bool] = lambda device_id: False
        self._problems: dict[str, Problem] = {}
        self._overs: list[Over] = []
        # Problems that came and went before they could be told of
        self._missed = 0
        self._queue: list[Waiting] = []
        self._ways = {way: _Way() for way in WAYS}
        # When messages were written in the last hour, about devices and by Actions
        self._sent: dict[str, deque[float]] = {"devices": deque(), "actions": deque(), NEEDED: deque()}
        self._gathers: float | None = None
        self._not_before = math.inf
        self._wake = asyncio.Event()
        self._to_send = {way: asyncio.Event() for way in WAYS}
        # When a daemon that ended unexpectedly was last told of, by the system's clock
        self._told_ended = 0.0
        self._tasks: list[asyncio.Task[None]] = []
        self._looks: asyncio.Task[None] | None = None
        self._given_now = now
        # What devices do counts from its start until the daemon begins to stop
        self._started = False
        self._to_keep = asyncio.Event()
        # The file is written in threads: one that comes late doesn't write what's older than what's there
        self._file_lock = threading.Lock()
        self._asked_to_write = self._written = 0
        # Not before it was read: it holds what's still to be sent
        self._may_write = False

    # What the daemon tells it

    def _now(self) -> float:
        return self._given_now() if self._given_now is not None else asyncio.get_running_loop().time()

    @property
    def _changed(self) -> bool:
        """Whether there's something new to keep in the file."""
        return self._to_keep.is_set()

    @_changed.setter
    def _changed(self, changed: bool) -> None:
        if changed:
            self._to_keep.set()
        else:
            self._to_keep.clear()

    async def start(self, last_alive: float | None = None) -> None:
        """Begin, before the first device starts. Whatever goes wrong here, the devices are to start."""
        try:
            await self.take_up(last_alive)
        except Exception:
            logger.exception("What was still to be sent couldn't be taken up")
        self._looks = asyncio.create_task(self._look_after(), name="notifications")
        self._tasks = [self._looks, asyncio.create_task(self._keep(), name="notifications-file")]
        self._tasks += [asyncio.create_task(self._send_all(way), name=f"notifications-{way}") for way in WAYS]

    async def take_up(self, last_alive: float | None = None) -> None:
        """Take up what the daemon before this one left.

        :param last_alive: when the daemon before this one was last seen running, by the system's clock
        """
        now = self._now()
        self._started = True
        # With it the file says that this one runs
        self._changed = True
        await self.settings_changed()
        try:
            async with asyncio.timeout(FILE_TIMEOUT):
                kept = await in_a_thread("read-notifications", self._load)
        except TimeoutError:
            logger.error("%s can't be read: what was to be sent isn't known", self._file)
            self._may_write = True
            return
        self._may_write = True
        self._restore(kept, now)
        if kept.running is not None:
            self._ended_unexpectedly(kept.running, last_alive)

    def devices_started(self) -> None:
        """Every device has been started: from now on one that isn't active isn't any more."""
        self._not_before = self._now() + HOLD
        self._wake.set()

    def close(self) -> None:
        """The daemon begins to stop: that its devices stop is no news. Messages are still taken, and sent."""
        self._started = False
        if self._looks is not None:
            self._looks.cancel()

    async def stop(self) -> None:
        """Keep what's still to be sent, once the devices have stopped."""
        self.close()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if not self._tasks:
            return
        self._tasks, self._looks = [], None
        self._changed = True
        try:
            async with asyncio.timeout(FILE_TIMEOUT):
                await self.save(running=False)
        except TimeoutError:
            logger.error("%s can't be written: what's still to be sent is lost", self._file)

    async def _keep(self) -> None:
        """Write the file when there's something new to keep. On its own: a disk that hangs holds up nothing else."""
        while True:
            await self._to_keep.wait()
            try:
                await self.save(running=True)
            except Exception:
                logger.exception("What's to be sent couldn't be kept")
            await asyncio.sleep(TICK)

    async def settings_changed(self) -> None:
        self._settings, self._left_out = await self._read(lambda: (self._service.values(), self._service.left_out()))
        for way in WAYS:
            # With other settings it's worth another try
            self._ways[way].not_before, self._ways[way].fails = 0.0, 0
            if not self._settings[way]:
                self._ways[way] = _Way()
        for one in self._queue:
            one.next_at, one.refused = 0.0, 0
        for problem in self._problems.values():
            problem.not_before = 0.0
        for over in self._overs:
            over.not_before = 0.0
        self._leave_ways_that_are_off()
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
            except Exception:
                logger.exception("What's wrong with devices couldn't be looked at, trying again")
            self._wake.clear()
            timeout = TICK if self._problems or self._overs else None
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
            if problem.told_at is None and now >= problem.not_before
        }
        again = float(self._settings["remind"] or 0.0) * HOUR
        # One whose message still waits isn't reminded of
        waiting = {device_id for one in self._queue if not one.about.sent for device_id in one.about.devices}
        reminded = [
            device_id
            for device_id, problem in open_ones.items()
            if again and problem.told_at is not None and now >= problem.told_at + again and device_id not in waiting
        ]
        overs = self._overs_to_tell(now)
        if not (overs or reminded or any(left <= 0 for left in due.values())):
            self._gathers = None
            return
        if self._gathers is None:
            self._gathers = now + GATHER
        # What follows soon after a message is told together
        last = self._sent["devices"][-1] if self._sent["devices"] else -math.inf
        if now < max(self._gathers, last + TOGETHER):
            return
        if not self._may_send("devices", now):
            for device_id, left in due.items():
                open_ones[device_id].held_back |= left <= 0
            return
        # One that comes a little later isn't worth a message of its own
        new = [one for one, left in due.items() if left <= min(TAKEN_ALONG, self._due_after(one) / 2)]
        for device_id in (*new, *reminded):
            open_ones[device_id].told_at = now
        for over in self._overs:
            if over.device in new:
                # The user still takes it for broken since the time before: that it's over is news then
                open_ones[over.device].known = True
        # What's told now of one that has a problem again is that
        self._overs = [over for over in self._overs if over not in overs and over.device not in (*new, *reminded)]
        self._gathers = None
        self._tell(new, reminded, overs, now)
        self._missed = 0

    def _overs_to_tell(self, now: float) -> list[Over]:
        """Those that are all right again and still are. One that has a problem that wasn't told of yet waits: it can
        be over in a moment, or it's told instead."""
        kept = []
        for over in self._overs:
            problem = self._problems.get(over.device)
            wanted = self._settings["over"] and over.device not in self._left_out
            if wanted and (problem is None or problem.told_at is None):
                kept.append(over)
            elif wanted and problem is not None:
                problem.known = True
        if len(kept) < len(self._overs):
            self._overs, self._changed = kept, True
        return [over for over in kept if over.device not in self._problems and now >= over.not_before]

    def _is_over(self, over: Over) -> None:
        self._overs = [*(one for one in self._overs if one.device != over.device), over]
        self._changed = True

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
            problem.told_at, problem.known, problem.held_back = None, False, False
        if status.state == RUNNING and problem.right_since is None:
            problem.right_since = now
        if problem.right_since is None or now < problem.right_since + SETTLED:
            return
        del self._problems[device_id]
        told = problem.told_at is not None or problem.known
        self._changed |= told
        if told and self._settings["over"]:
            self._is_over(Over(device_id, self._name(device_id), problem.right_since - problem.since))
        elif not told and problem.held_back:
            self._missed += 1
            self._changed = True

    def _name(self, device_id: str) -> str:
        return self._devices.get(device_id, ("A device", ""))[0]

    def _may_send(self, what: str, now: float) -> bool:
        sent = self._sent[what]
        while sent and sent[0] <= now - HOUR:
            sent.popleft()
        return len(sent) < (NEEDED_MOST if what == NEEDED else int(self._settings["most"] or 1))

    def _link(self, device_id: str = "") -> str:
        """The page a message opens: a device's, or Mycodo's first. Nothing when it isn't known where that is."""
        address = str(self._settings["address"] or "")
        return f"{address}/devices/{device_id}" if address and device_id else address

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
            lines.append(f"{what} came and went before you could be told.")
        output = any(self._devices.get(one, ("", ""))[1] == DeviceKind.OUTPUT for one in new)
        look = {"priority": 4 if output else 3, "tag": "warning" if wrong else "white_check_mark"}
        told_of = [*wrong, *(over.device for over in overs)]
        look["link"] = self._link(told_of[0] if len(told_of) == 1 else "")
        full = Mail(", ".join(titles), "\n".join(lines), **look)  # type: ignore[arg-type]
        short = Mail(", ".join(plain), "What it is, is on Mycodo's pages.", **look)  # type: ignore[arg-type]
        self._sent["devices"].append(now)
        self._write(now, full, short, About(tuple(wrong), tuple(overs)))

    def _write(self, now: float, full: Mail, short: Mail, about: About) -> None:
        """Queue a message of Mycodo's own, one for each way that's set up."""
        for way in WAYS:
            if self._settings[way]:
                mail = short if way == NTFY and not self._settings["ntfy_details"] else full
                self._put(Waiting(way, self._named(mail), now, about))

    def _named(self, mail: Mail) -> Mail:
        name = self._settings["name"]
        return replace(mail, title=f"{name}: {mail.title}") if name else mail

    def _put(self, one: Waiting) -> None:
        self._queue.append(one)
        if len(self._queue) > QUEUE_MOST:
            # The oldest of what Actions want sent, before what's wrong with a device
            left = next((one for one in self._queue if one.device is not None), None) or next(
                (one for one in self._queue if not one.about.ended), self._queue[0]
            )
            left.log.warning("A message is given up, since %s others wait: %s", QUEUE_MOST, left.mail.title)
            self._give_up(left)
        self._changed = True
        self._wake.set()
        self._to_send[one.way].set()

    def _leave_ways_that_are_off(self) -> None:
        """What waits for a way that's switched off is told by the others."""
        for one in [one for one in self._queue if not self._settings[one.way]]:
            self._give_up(one)
            if one.about.ended and not one.about.sent and not any(other.about.ended for other in self._queue):
                about = About(ended=True)
                self._queue += [Waiting(way, one.mail, one.at, about) for way in WAYS if self._settings[way]]

    def _give_up(self, one: Waiting, wait: float = 0.0) -> None:
        """Take a message out that wasn't sent. If none of its ways sent it, what it tells of counts as not told.

        :param wait: seconds until that's told anew
        """
        self._drop(one)
        if one.about.sent or any(other.about is one.about for other in self._queue):
            return
        for device_id in one.about.devices:
            problem = self._problems.get(device_id)
            # One that was told of later, as a reminder, has that message
            if problem is not None and problem.told_at is not None and problem.told_at <= one.at + 1:
                problem.told_at, problem.held_back = None, True
                problem.not_before = self._now() + wait
        later = {over.device for other in self._queue for over in other.about.overs}
        for over in one.about.overs:
            if over.device not in later and all(over.device != other.device for other in self._overs):
                self._is_over(replace(over, not_before=self._now() + wait))

    def _ended_unexpectedly(self, boot: str, last: float | None) -> None:
        """The daemon before this one ended without stopping. That's told whatever the most in an hour is."""
        if not self._on:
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
        # One that still waits says the same of an earlier time
        for one in [one for one in self._queue if one.about.ended]:
            self._drop(one)
        mail = Mail(title, text, 4, "warning")
        self._write(self._now(), mail, mail, About(ended=True))

    # What Actions want sent

    def send(
        self,
        device: tuple[str, str],
        text: str,
        title: str = "",
        by: Iterable[str] = (),
        to: Sequence[str] = (),
        needed: str = "",
        page: str = "",
    ) -> str:
        """Queue a message of a device's, given by its ID and name. Returns a line that says how it's sent. Raises
        ModuleError when it isn't, but for one that goes by all that's set up while nothing is.

        :param needed: ``now``, ``still`` or ``soon`` when somebody has something to do. Those are counted apart
        :param page: the device whose page it opens, when that's another
        """
        set_up = [way for way in WAYS if self._settings[way]]
        ways = list(dict.fromkeys(by)) or set_up
        for way in ways:
            if way not in WAYS:
                raise ModuleError(f"A message can be sent by {' or '.join(WAYS)}, not by {way}")
            if way not in set_up:
                raise ModuleError(f"Not sent: {_NAMES[way]} isn't set up on the Notifications page")
        if not ways:
            # By all that's set up, and that's nothing yet: as it was asked for, and no fault of the device
            return f"{NOT_SENT} neither ntfy nor email is set up on the Notifications page"
        try:
            others = tuple(addresses("\n".join(to)))
        except ValueError as error:
            raise ModuleError(f"Not sent: {error}") from None
        now = self._now()
        what = NEEDED if needed else "actions"
        may = self._may_send(what, now)
        if needed == "still" and len(self._sent[what]) >= STILL_MOST:
            raise ModuleError(
                f"Not sent: after {STILL_MOST} messages in an hour about what's to do, nothing is told of again"
            )
        if not may:
            most = f"{self._settings['most']} messages in an hour is the most, as set on the Notifications page"
            if needed:
                most = f"{NEEDED_MOST} messages in an hour about what's to do is the most"
            raise ModuleError(f"Not sent: {most}")
        self._sent[what].append(now)
        text, title = text[:TEXT_MOST], title.strip()[: sending.TITLE_MOST] or device[1]
        for way in ways:
            link, priority = self._link(page or device[0]), 4 if needed in ("now", "still") else 3
            mail = Mail(title, text, priority, to=others if way == EMAIL else (), link=link)
            self._put(Waiting(way, self._named(mail), now, device=device))
        return f"To be sent by {' and '.join(_NAMES[way] for way in ways)}"

    async def test(self, way: str) -> None:
        """Send one now, past the queue. Raises NotSent with what the server said."""
        await self.settings_changed()
        if way not in WAYS or not self._settings[way]:
            raise NotSent("It isn't set up")
        mail = self._named(Mail("A test", "This is a test from Mycodo. Messages arrive here.", tag="white_check_mark"))
        try:
            async with asyncio.timeout(TEST_TIMEOUT):
                await self._send_now(way, mail)
        except TimeoutError:
            raise NotSent(
                f"The server hasn't answered in {TEST_TIMEOUT:g} seconds. The test can still arrive"
            ) from None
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
        # Devices that an earlier message tells of, which still waits: what's told of one arrives in order
        before: set[str] = set()
        for one in [one for one in self._queue if one.way == way]:
            now, how = self._now(), self._ways[way]
            if now < how.not_before:
                return
            if one not in self._queue:
                continue
            if now < one.next_at or before & one.about.all_devices:
                before |= one.about.all_devices
                continue
            log = one.log
            try:
                await self._send_now(way, self._as_late(one, now))
            except SomeRefused as error:
                log.warning("%s", without_addresses(str(error)))
                self._was_sent(one)
            except NotSent as error:
                how.error, how.failed_at = str(error), datetime.now(UTC)
                said = without_addresses(str(error))
                one.tries += 1
                one.refused += error.final or error.unsure
                one.unsure = error.unsure
                self._changed = True
                if one.refused >= FEW and error.unsure:
                    log.error("It isn't known whether a message was sent (%s): %s", one.mail.title, said)
                    # More often than not it was
                    self._know(one.about)
                    self._drop(one)
                    continue
                if one.refused >= FEW and one.about.ended and not one.about.sent:
                    # Nothing would tell of it anew: it's kept for a day, or until the settings are changed
                    log.error("It's refused, and tried again in a day (%s): %s", one.mail.title, said)
                    one.refused, one.next_at = 0, self._now() + GIVEN_UP
                    continue
                if one.refused >= FEW:
                    log.error("A message is given up, since it's refused (%s): %s", one.mail.title, said)
                    self._give_up(one, wait=GIVEN_UP)
                    continue
                if now - one.at > GIVEN_UP and not one.about.ended:
                    log.error("A message is given up after a day (%s): %s", one.mail.title, said)
                    self._give_up(one)
                    continue
                (log.warning if one.tries == 1 else log.debug)("Not sent yet, and tried again: %s", said)
                if not error.reached:
                    how.fails += 1
                    wait = error.wait if error.wait is not None else _wait(how.fails)
                    how.not_before = self._now() + (min(wait, AWAY_MOST) if error.away else wait)
                    return
                one.next_at = self._now() + (UNSURE_AGAIN[one.refused - 1] if error.unsure else _wait(one.tries))
                before |= one.about.all_devices
                continue
            else:
                self._was_sent(one)
                log.info("Sent by %s: %s", _NAMES[way], one.mail.title)
            self._drop(one)

    def _drop(self, one: Waiting) -> None:
        if one in self._queue:
            self._queue.remove(one)
        self._changed = True
        self._wake.set()

    def _was_sent(self, one: Waiting) -> None:
        self._went(one.way)
        self._know(one.about)
        # The server answers again: one it didn't answer before needn't wait for its time
        for other in self._queue:
            if other.way == one.way and other.unsure and other is not one:
                other.unsure, other.next_at = False, 0.0

    def _know(self, about: About) -> None:
        """The user knows of what a message tells."""
        about.sent = True
        for device_id in about.devices:
            if device_id in self._problems:
                self._problems[device_id].known = True

    def _went(self, way: str) -> None:
        self._ways[way] = _Way(last_sent=datetime.now(UTC))

    def _as_late(self, one: Waiting, now: float) -> Mail:
        """The message as it's sent now: one that waited says when it's from."""
        if now - one.at < LATE or not (from_then := self._when(one.at, now)):
            return one.mail
        return replace(one.mail, text=f"{one.mail.text}\n\nThis is from {from_then}. It couldn't be sent before.")

    async def _send_now(self, way: str, mail: Mail) -> None:
        settings = dict(self._settings)
        try:
            await in_a_thread(f"send-{way}", lambda: self._send(way, settings, mail))
        except (NotSent, SomeRefused):
            raise
        except Exception as error:
            logger.exception("A message couldn't be sent by %s", _NAMES[way])
            raise NotSent(f"{type(error).__name__}: {error}", reached=True) from None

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
                list(found["overs"]),
                int(found["missed"]),
                found["running"],
                float(found["ended"]),
            )
        except FileNotFoundError:
            return _Kept()
        except Exception as error:
            logger.warning("%s couldn't be read, so what was to be sent is lost: %s", self._file, error)
            return _Kept()

    def _restore(self, kept: _Kept, now: float) -> None:
        clock = time.time()
        self._told_ended, self._missed = kept.ended, kept.missed

        def ago(at: Any) -> float:
            """When something was, by the loop's clock. Now, when the system's clock was wrong then or is."""
            if not math.isfinite(at := float(at)):
                raise ValueError(at)
            return now - min(max(clock - at, 0.0), AGO_MOST) if self._clock_right() else now

        def over_of(one: Mapping[str, Any]) -> Over:
            lasted = float(one["lasted"])
            if not math.isfinite(lasted):
                raise ValueError(lasted)
            return Over(str(one["device"]), str(one["name"]), min(max(lasted, 0.0), AGO_MOST))

        for device_id, one in kept.problems.items():
            try:
                told_at = ago(one["told_at"]) if one["told_at"] is not None else None
                since, known = ago(one["since"]), bool(one["known"])
                self._problems[device_id] = Problem(str(one["message"]), since, None, told_at, known)
            except _NOT_AS_WRITTEN:
                continue
        # Those of one message that goes several ways
        abouts: dict[int, About] = {}
        for one in kept.queue:
            try:
                said = one["mail"]
                to = tuple(str(address) for address in said["to"])
                look, link = (int(said["priority"]), str(said["tag"])), str(said.get("link") or "")
                mail = Mail(str(said["title"]), str(said["text"]), *look, to, link)
                device = (str(one["device"][0]), str(one["device"][1])) if one["device"] else None
                devices, overs = tuple(str(told) for told in one["devices"]), tuple(over_of(o) for o in one["overs"])
                about = About(devices, overs, bool(one["ended"]), bool(one["sent"]))
                about = abouts.setdefault(int(one["about"]), about)
                if one["way"] in WAYS:
                    refused = min(max(int(one["refused"]), 0), FEW - 1)
                    self._queue.append(Waiting(one["way"], mail, ago(one["at"]), about, refused=refused, device=device))
            except _NOT_AS_WRITTEN:
                continue
        for one in kept.overs:
            try:
                self._is_over(over_of(one))
            except _NOT_AS_WRITTEN:
                continue
        # Switched off while Mycodo didn't run
        self._leave_ways_that_are_off()
        if not self._clock_right():
            # When they were isn't known: they don't count as sent just now
            return
        try:
            self._sent["devices"].extend(sorted(when for at in kept.sent if (when := ago(at)) > now - HOUR))
        except _NOT_AS_WRITTEN:
            self._sent["devices"].clear()

    async def save(self, running: bool) -> None:
        """Write the file, if there's something new to keep."""
        changed, self._changed = self._changed, False
        if self._file is None or not changed or not self._may_write:
            return
        now, clock = self._now(), time.time()

        def said(over: Over) -> dict[str, Any]:
            return {"device": over.device, "name": over.name, "lasted": over.lasted}

        abouts = {about: number for number, about in enumerate({one.about: None for one in self._queue})}
        kept = {
            "running": self._this_boot() if running else None,
            "ended": self._told_ended,
            "problems": {
                device_id: {
                    "message": one.message,
                    "since": clock - (now - one.since),
                    "told_at": clock - (now - one.told_at) if one.told_at is not None else None,
                    "known": one.known,
                }
                for device_id, one in self._problems.items()
                if one.told_at is not None or one.known
            },
            "queue": [
                {
                    "way": one.way,
                    "mail": asdict(one.mail),
                    "at": clock - (now - one.at),
                    "device": one.device,
                    "about": abouts[one.about],
                    "devices": one.about.devices,
                    "overs": [said(over) for over in one.about.overs],
                    "ended": one.about.ended,
                    "sent": one.about.sent,
                    "refused": one.refused,
                }
                for one in self._queue
            ],
            "sent": [clock - (now - at) for at in self._sent["devices"]],
            "overs": [said(over) for over in self._overs],
            "missed": self._missed,
        }
        self._asked_to_write += 1
        text, number = json.dumps(kept), self._asked_to_write
        try:
            await in_a_thread("write-notifications", lambda: self._write_file(text, number))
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
# What comes of a file that isn't as it was written
_NOT_AS_WRITTEN = (KeyError, IndexError, TypeError, ValueError, OverflowError)


def _wait(tries: int) -> float:
    return AGAIN[min(tries, len(AGAIN)) - 1]
