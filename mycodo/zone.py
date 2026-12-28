"""The system's time zone, as one object that knows when its clocks change.

What goes by the time of day (a schedule, a day of a program) is read with this zone. Not with
``datetime.now().astimezone()``: that zone is a fixed offset, right today and an hour off after the next
change of the clocks. The daemon and the web server both ask here, so a drawing shows what runs.
"""

import contextlib
import functools
import logging
import os
from collections.abc import Mapping
from pathlib import Path
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

LOCALTIME = Path("/etc/localtime")
TIMEZONE = Path("/etc/timezone")


def zone_named(name: str) -> ZoneInfo | None:
    """The zone of an IANA name such as Europe/Berlin, or None for what isn't one."""
    name = name.strip().removeprefix(":")
    if not name or name.startswith(("/", ".")) or "\\" in name:
        return None
    try:
        return ZoneInfo(name)
    except (OSError, ValueError, KeyError):
        # ZoneInfoNotFoundError is a KeyError, for a name there's no zone of
        return None


def find_zone(
    environment: Mapping[str, str] | None = None, localtime: Path = LOCALTIME, timezone: Path = TIMEZONE
) -> ZoneInfo | None:
    """The zone the system is set to: TZ, else what /etc/localtime links to, else /etc/timezone."""
    environment = os.environ if environment is None else environment
    named = [environment.get("TZ", "")]
    try:
        linked = localtime.resolve().as_posix()
    except OSError:
        linked = ""
    if "/zoneinfo/" in linked:
        named.append(linked.split("/zoneinfo/", 1)[1])
    with contextlib.suppress(OSError, ValueError):
        named.append(timezone.read_text(encoding="utf-8").strip())
    for name in named:
        found = zone_named(name)
        if found is not None:
            return found
    return None


@functools.cache
def system_zone() -> ZoneInfo:
    """The system's zone, made once in a process. One that's changed is taken up at the next start."""
    found = find_zone()
    if found is None:
        logger.warning("The system's time zone couldn't be found. Times of day are read as UTC")
        return ZoneInfo("UTC")
    return found
