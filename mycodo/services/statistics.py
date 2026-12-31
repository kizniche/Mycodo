"""Anonymous statistics: what an installation tells Mycodo's maintainer about itself once a day, unless it's turned off.

Very little until Mycodo 9 is released: see ``report()``, which is all of it. It goes to the statistics that Mycodo 8's
installations send theirs to, in the form they use: InfluxDB's line protocol, one measurement for each value.
"""

import hashlib
import logging
import secrets
import sys
import urllib.request
from base64 import b64encode
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mycodo import __version__
from mycodo.services.settings import SettingsService

logger = logging.getLogger("mycodo.statistics")

# Whether they're sent: "on" or "off". They are from the start, which the installer says.
STATISTICS, ON, OFF = "statistics", "on", "off"
# What this installation is called in them where the hardware gives nothing to go by, when they were sent last, and
# what was sent then, to the letter. All of it goes when they're turned off.
STATISTICS_ID, STATISTICS_SENT, STATISTICS_REPORT = "statistics.id", "statistics.sent", "statistics.report"
SENT_EVERY = timedelta(days=1)
# After one that didn't arrive
AGAIN_AFTER = timedelta(hours=6)
TIMEOUT = 10.0

# Every installation of Mycodo 8 has this user and its password too, in public. It can only write.
ADDRESS = "http://fungi.kylegabriel.com:8086/write?db=mycodo_stats"
USER = "mycodo_stats"
PASSWORD = "Io8Nasr5JJDdhPOj32222"

# Where a report that wasn't sent yet has no ID: one is made up as it's sent
NO_ID_YET = "(made up when it's first sent)"

Send = Callable[[str], None]


@dataclass(frozen=True)
class Told:
    """One value that's sent: its name in the statistics, and the value as it's sent."""

    name: str
    value: str


def _system_version(root: Path) -> str:
    """The number of the operating system's release, as Mycodo 8 sends it: 12.0, 24.04."""
    try:
        text = (root / "etc/os-release").read_text(encoding="utf-8")
        found = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        return str(float(found["VERSION_ID"].strip().strip("\"'")))
    except (OSError, ValueError, KeyError):
        return "0.0"


def _pi_revision(root: Path) -> str:
    """The code that says which Raspberry Pi this is, the same on each one of that model. "0000" on others."""
    try:
        for line in (root / "proc/cpuinfo").read_text(encoding="utf-8", errors="replace").splitlines():
            name, _, value = line.partition(":")
            if name.strip() == "Revision" and value.strip().isalnum():
                return value.strip()
    except OSError:
        pass
    return "0000"


def _card(root: Path) -> str | None:
    """The address of the first network card that's built in, for a computer whose card isn't called eth0."""

    def read(file: Path) -> str:
        try:
            return file.read_text(encoding="ascii")
        except (OSError, ValueError):
            return ""

    try:
        # Wired ones first: enp3s0 comes before wlan0. A bridge or a container's has no "device". One in a USB
        # socket comes last: it may be gone tomorrow.
        cards = sorted(
            (card for card in (root / "sys/class/net").iterdir() if (card / "device").exists()),
            key=lambda card: ("usb" in str((card / "device").resolve().relative_to(root.resolve())), card.name),
        )
    except OSError:
        return None
    for card in cards:
        address = read(card / "address")
        # 0: the address the card was made with, and not one that was made up for it
        if address.strip("0:\n") and read(card / "addr_assign_type").strip() in ("0", ""):
            return address
    return None


def hardware_id(root: Path = Path("/")) -> str:
    """The same for each installation on one computer, so one that's installed anew isn't counted twice. "" when
    there's nothing to make it of.

    It's what Mycodo 8 calls the computer too, worked out as it does that to the letter: so it's seen how many go from
    8 to 9. Where Mycodo 8 found nothing, and gave all of those the same ID, it goes by another network card.
    """
    serial, address = "0", "ER"
    try:
        # With the ends of the lines: a serial number that's shorter takes its own along there
        for line in (root / "proc/cpuinfo").read_text(encoding="utf-8", errors="replace").splitlines(keepends=True):
            if line.startswith("Serial"):
                serial = line[10:26]
    except OSError:
        serial = "ER"
    try:
        # With the end of its line
        address = (root / "sys/class/net/eth0/address").read_bytes().decode("ascii") or "0"
    except (OSError, ValueError):
        if not serial.strip("0ER\n"):
            card = _card(root)
            if card is None:
                return ""
            address = card
    return hashlib.sha256(f"{serial}_{address}".encode()).hexdigest()[:10]


def report(outputs: int, root: Path = Path("/")) -> tuple[Told, ...]:
    """All that's sent besides the installation's ID."""
    return (
        Told("Mycodo_revision", __version__),
        Told("os_version", _system_version(root)),
        Told("RPi_revision", _pi_revision(root)),
        # The statistics count an installation in a week by this one
        Told("num_relays", str(outputs)),
    )


def lines(installation: str, told: tuple[Told, ...]) -> str:
    """As InfluxDB takes it. Every value is text there, also a number: they always were.

    The first number of the version is said with each: an installation of Mycodo 8 on the same computer has the same
    ID, and doesn't say it, so what the two send is told apart.
    """
    major = __version__.split(".")[0]

    def text(value: str) -> str:
        return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")

    return "".join(f'{one.name},anonymous_id={installation},major={major} value="{text(one.value)}"\n' for one in told)


def runs_installed(prefix: str = "") -> bool:
    """Whether the Python that runs is the one of an installed release, by the file its installation wrote."""
    return (Path(prefix or sys.prefix).parent / "release.json").is_file()


def send(text: str) -> None:
    """Send a report. Raises OSError when it doesn't arrive."""
    # Asked here once more, of the Python itself: a trial of the web interface can pass for an installation, to show
    # the pages of one, and isn't to be counted
    if not runs_installed():
        raise OSError("This Mycodo wasn't installed with mycodo-admin")
    request = urllib.request.Request(ADDRESS, data=text.encode(), method="POST")  # noqa: S310
    request.add_header("Authorization", f"Basic {b64encode(f'{USER}:{PASSWORD}'.encode()).decode()}")
    request.add_header("Content-Type", "application/octet-stream")
    request.add_header("User-Agent", "Mycodo")
    with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:  # noqa: S310
        if answer.status != 204:
            raise OSError(f"The statistics server answered {answer.status}")


class Statistics:
    """Whether statistics are sent, and sending them once a day."""

    def __init__(
        self,
        settings: SettingsService,
        outputs: Callable[[], int],
        installed: Callable[[], bool],
        send: Send = send,
        root: Path = Path("/"),
    ) -> None:
        """
        :param outputs: how many Outputs there are
        :param installed: whether this is an installation: a checkout that somebody runs sends nothing
        :param root: where the system's files are. Another place in the tests
        """
        self._settings, self._outputs, self._installed, self._send, self._root = (
            settings,
            outputs,
            installed,
            send,
            root,
        )
        self._tried: datetime | None = None
        self._hardware: str | None = None

    @property
    def id(self) -> str:
        """What this installation is called. "" for one that's still to be made up."""
        if self._hardware is None:
            self._hardware = hardware_id(self._root)
        return self._hardware or str(self._settings.get(STATISTICS_ID))

    @property
    def possible(self) -> bool:
        return self._installed()

    @property
    def on(self) -> bool:
        return bool(self._settings.get(STATISTICS) == ON)

    def turn(self, on: bool) -> None:
        self._settings.set(STATISTICS, ON if on else OFF)
        if not on:
            self._settings.set(STATISTICS_ID, "")
            self._settings.set(STATISTICS_SENT, "")
            self._settings.set(STATISTICS_REPORT, "")
        self._tried = None

    def about(self) -> Mapping[str, Any]:
        """For the page: whether they're sent, and when they were last."""
        return {
            "possible": self.possible,
            "on": self.on,
            "sent": self._settings.get(STATISTICS_SENT) if self.on else "",
        }

    def collected(self) -> Mapping[str, Any]:
        """The report that was sent last, to the letter, and when. With none: the one that would be sent now."""
        sent, text = self._settings.get(STATISTICS_SENT), self._settings.get(STATISTICS_REPORT)
        if not (self.on and sent and text):
            sent, text = "", lines(self.id or NO_ID_YET, report(self._outputs(), self._root))
        return {"possible": self.possible, "on": self.on, "sent": sent, "text": text, "to": urlsplit(ADDRESS).netloc}

    def send_if_due(self, now: datetime | None = None) -> bool:
        """Send them if it's time to. Returns whether they were sent. One that doesn't arrive is tried again later,
        and nobody is bothered with it."""
        now = now or datetime.now(UTC)
        if not self.possible or not self.on or not self._is_time(now):
            return False
        installation = self.id
        if not installation:
            installation = secrets.token_hex(5)
            self._settings.set(STATISTICS_ID, installation)
        self._tried = now
        try:
            text = lines(installation, report(self._outputs(), self._root))
            self._send(text)
        except Exception as error:
            logger.info("The anonymous statistics weren't sent: %s", error)
            return False
        if self.on:
            # They weren't turned off meanwhile
            self._settings.set(STATISTICS_REPORT, text)
            self._settings.set(STATISTICS_SENT, now.isoformat())
        return True

    def _is_time(self, now: datetime) -> bool:
        if self._tried is not None and timedelta(0) <= now - self._tried < AGAIN_AFTER:
            return False
        try:
            since = now - datetime.fromisoformat(self._settings.get(STATISTICS_SENT))
        except (TypeError, ValueError):
            return True
        # One from the future: the clock was wrong then
        return since >= SENT_EVERY or since < timedelta(0)
