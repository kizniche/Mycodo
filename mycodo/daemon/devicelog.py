"""The newest log lines of each device, kept in memory for the device's page.

Every device logs to ``mycodo.device.<its ID>``, and those lines go to the system's journal
with the rest of the daemon's. This keeps the last few of each device as well, so the web
interface can show them on the device's page without reading the journal.
"""

import logging
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime

# The logger every device's logger is under
DEVICE_LOGGER = "mycodo.device"
# Lines kept for a device, and devices lines are kept for
LINES = 200
DEVICES = 500
# Characters of a line that are kept
LINE_MAX = 2000

Line = dict[str, str]


class DeviceLog(logging.Handler):
    def __init__(self, on_line: Callable[[str, Line], None] | None = None) -> None:
        """
        :param on_line: called with the device's ID and each new line, from whichever thread logged it
        """
        super().__init__(level=logging.DEBUG)
        self._lines: dict[str, deque[Line]] = {}
        self._on_line = on_line

    def emit(self, record: logging.LogRecord) -> None:
        # Called with the handler's lock held, from the thread that logged
        try:
            # The part of the logger's name after mycodo.device: a module that logs through a logger
            # of its own under the device's still logs for the device
            device_id = record.name.removeprefix(DEVICE_LOGGER + ".").split(".", 1)[0]
            # The line as it was logged. A traceback that came with it stays in the journal.
            line = {
                "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
                "level": record.levelname.lower(),
                "message": record.getMessage()[:LINE_MAX],
            }
            lines = self._lines.get(device_id)
            if lines is None:
                if len(self._lines) >= DEVICES:
                    # The device that has been quiet the longest makes room
                    del self._lines[next(iter(self._lines))]
                lines = self._lines[device_id] = deque(maxlen=LINES)
            else:
                # Most recently heard from is last
                self._lines[device_id] = self._lines.pop(device_id)
            lines.append(line)
            if self._on_line is not None:
                self._on_line(device_id, line)
        except Exception:
            self.handleError(record)

    def lines(self, device_id: str) -> list[Line]:
        """A device's newest lines, the oldest first."""
        self.acquire()
        try:
            return list(self._lines.get(device_id, ()))
        finally:
            self.release()
