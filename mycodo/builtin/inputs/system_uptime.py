"""How long the computer Mycodo runs on has been on."""

from pathlib import Path

from mycodo.module import Input, InputModule, ModuleError

MODULE: InputModule = {
    "kind": "input",
    "id": "system_uptime",
    "name": "Uptime",
    "manufacturer": "Linux",
    "description": "How long ago the computer Mycodo runs on was started. A graph of it shows every restart, also one "
    "nobody asked for, such as after a power cut.",
    "interfaces": ["none"],
    "period": 3600,
    "measurements": [{"channel": 0, "kind": "duration_time", "unit": "day", "name": "Uptime"}],
}

UPTIME = Path("/proc/uptime")


class SystemUptime(Input):
    def measure(self) -> dict[int, float]:
        try:
            return {0: float(UPTIME.read_text().split()[0]) / 86400}
        except (OSError, ValueError, IndexError) as error:
            raise ModuleError(f"Linux doesn't say how long it has been running: {error}") from None
