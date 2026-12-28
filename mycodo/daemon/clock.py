"""Whether the system's clock is right, for what goes by the time of day.

A Raspberry Pi without a clock chip starts at a wrong time, until it has asked a time server. Lights
that are on from 6 to 20 would follow that. The clock counts as right when:

- the kernel says it's synchronized, as systemd's timedatectl asks it;
- or the system has a clock chip whose own time isn't earlier than the last time Mycodo saw, and the
  system's clock agrees with it. The chip's time is read: a Pi 5 has a chip that starts at 1970 without
  a battery;
- or a user says that it is;
- or it was, since this system started.

Once right, it stays so: a system that loses its network keeps good time for long.
"""

import contextlib
import ctypes
import logging
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)

# Where the kernel lists the clock chips, and what it calls this start of the system
CHIPS = Path("/sys/class/rtc")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
# Microseconds of the kernel's own estimate of its error from which it isn't synchronized (systemd's)
NOT_SYNCHRONIZED = 16_000_000
# No clock is right that says it's earlier than this, 2026-12-01: there was no Mycodo 9 to run
EARLIEST = 1796083200.0
# Seconds a clock chip and the system's clock can be apart: a chip drifts by some seconds a week
AGREES = 60.0


class _Timex(ctypes.Structure):
    """The beginning of the kernel's struct timex, and more room than the rest of it takes."""

    _fields_ = (
        ("modes", ctypes.c_uint),
        ("offset", ctypes.c_long),
        ("freq", ctypes.c_long),
        ("maxerror", ctypes.c_long),
        ("esterror", ctypes.c_long),
        ("rest", ctypes.c_char * 512),
    )


def synchronized() -> bool:
    """Whether the kernel says that the clock was set by a time server not long ago."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        asked = _Timex()
        # With modes 0 it only tells
        answered = ctypes.CDLL(None, use_errno=True).adjtimex(ctypes.byref(asked))
    except (OSError, AttributeError):
        return False
    return bool(answered >= 0 and asked.maxerror < NOT_SYNCHRONIZED)


class Clock:
    """The system's clock. ``look()`` asks the system, so it's for a thread; ``right`` is what it found."""

    def __init__(
        self,
        file: Path | None = None,
        chips: Path = CHIPS,
        boot_id: Path = BOOT_ID,
        synchronized: Callable[[], bool] = synchronized,
        now: Callable[[], float] = time.time,
        linux: bool | None = None,
    ) -> None:
        """
        :param file: touched while the clock is right, so its time is the last one that was known to be
            right. It holds which start of the system that was in.
        :param linux: anything else isn't a Pi, and its clock is taken as right
        """
        self._file, self._chips, self._boot_id = file, chips, boot_id
        self._synchronized, self._now = synchronized, now
        self.right = not (sys.platform.startswith("linux") if linux is None else linux)

    def look(self) -> bool:
        """Ask the system whether its clock is right, unless that's known already. A user can say that it is
        while the system is asked, so its no isn't written."""
        if not self.right and (self._synchronized() or self._was_right() or self._as_a_chip_says()):
            self.right = True
        return self.right

    def user_says_right(self) -> None:
        self.right = True

    def save(self) -> None:
        """Note the time, as one that was right. Nothing while it isn't known to be."""
        if self._file is None or not self.right:
            return
        try:
            self._file.write_text(self._this_start(), encoding="utf-8")
            os.utime(self._file, (self._now(), self._now()))
        except OSError as error:
            logger.warning("%s couldn't be written: %s", self._file, error)

    def _this_start(self) -> str:
        with contextlib.suppress(OSError):
            return self._boot_id.read_text(encoding="utf-8").strip()
        return ""

    def _was_right(self) -> bool:
        """It was right before in this start of the system: only the daemon was started again."""
        if self._file is None:
            return False
        try:
            saved = self._file.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return False
        return bool(saved) and saved == self._this_start()

    def _last_right(self) -> float:
        if self._file is not None:
            with contextlib.suppress(OSError):
                return max(self._file.stat().st_mtime, EARLIEST)
        return EARLIEST

    def _as_a_chip_says(self) -> bool:
        try:
            chips = sorted(self._chips.iterdir())
        except OSError:
            return False
        for chip in chips:
            try:
                says = float((chip / "since_epoch").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if says >= self._last_right() and abs(says - self._now()) <= AGREES:
                return True
        return False
