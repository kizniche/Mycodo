"""The system's load average, and how much of the processor's time is used."""

import os
from pathlib import Path

from mycodo.module import Input, InputModule, ModuleError

MODULE: InputModule = {
    "kind": "input",
    "id": "system_cpu_load",
    "name": "CPU load",
    "manufacturer": "Linux",
    "description": "How busy the computer Mycodo runs on is: how many programs wanted its processor over the last 1, "
    "5 and 15 minutes, and how much of the processor's time was used, in percent.",
    "interfaces": ["none"],
    "period": 30,
    "measurements": [
        {
            "channel": 0,
            "kind": "cpu_load_1m",
            "unit": "cpu_load",
            "help": "How many programs had the processor or waited for it. As many as it has cores is fully busy.",
        },
        {"channel": 1, "kind": "cpu_load_5m", "unit": "cpu_load"},
        {"channel": 2, "kind": "cpu_load_15m", "unit": "cpu_load"},
        {
            "channel": 3,
            "kind": "cpu_use",
            "unit": "percent",
            "help": "Of all cores together, since the measurement before. So there's none at the first one.",
        },
    ],
}

STAT = Path("/proc/stat")


class SystemCpuLoad(Input):
    def setup(self) -> None:
        self.before: tuple[int, int] | None = None

    def measure(self) -> dict[int, float]:
        one, five, fifteen = os.getloadavg()
        values = {0: one, 1: five, 2: fifteen}
        now, before = _times(), self.before
        self.before = now
        # Counted in hundredths of a second: nothing has passed when it's asked twice at once
        if before is not None and now[1] > before[1]:
            idle = (now[0] - before[0]) / (now[1] - before[1])
            # Linux says itself that the time spent waiting for a disk can go back
            values[3] = 100 * min(1.0, max(0.0, 1 - idle))
        return values


def _times() -> tuple[int, int]:
    """How long the cores had nothing to do since the computer started, and all their time."""
    try:
        # user, nice, system, idle, iowait, irq, softirq, steal. What's after them is in user and nice already
        words = STAT.read_text().split("\n", 1)[0].split()
        times = [int(word) for word in words[1:9]]
        return times[3] + times[4], sum(times)
    except (OSError, ValueError, IndexError) as error:
        raise ModuleError(f"Linux doesn't say how busy the processor is: {error}") from None
