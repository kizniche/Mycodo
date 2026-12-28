"""The system's load average."""

import os

from mycodo.module import Input, InputModule

MODULE: InputModule = {
    "kind": "input",
    "id": "system_cpu_load",
    "name": "CPU load",
    "manufacturer": "Linux",
    "description": "How busy the computer Mycodo runs on has been over the last 1, 5 and 15 minutes.",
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
    ],
}


class SystemCpuLoad(Input):
    def measure(self) -> dict[int, float]:
        one, five, fifteen = os.getloadavg()
        return {0: one, 1: five, 2: fifteen}
