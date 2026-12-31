"""How the computer that Mycodo runs on is doing. This file is read as data, and never run."""

BLUEPRINT = {
    "id": "system_measurements",
    "name": "System Measurements",
    "version": "1.1",
    "author": "Mycodo",
    "requires_mycodo": "9.0",
    "description": "Watches the computer that Mycodo runs on: its temperature, processor, memory, disk, fan and power "
    "supply. It needs no sensors, so it's a good first look at Inputs and dashboards.",
    "needs": "Nothing but the computer itself. What it can't measure, such as the speed of a fan it doesn't have, is "
    "left out.",
    "guide": [
        "Everything it adds is an ordinary Input or widget. Change it afterwards as you like, or take it as an example "
        "for your own.",
    ],
    "questions": [
        {
            "id": "every",
            "type": "duration",
            "label": "Measure every",
            "min": 5,
            "max": 86400,
            "help": "Empty: as often as each of them suggests. That's every 30 seconds for the fan and the processor, "
            "and once an hour for the disk.",
        },
    ],
    "add": [
        {
            "as": "heat",
            "input": "system_temperature",
            "about": "The processor's temperature. A Raspberry Pi slows itself down from 80 °C.",
            "period": {"answer": "every"},
        },
        {
            "as": "load",
            "input": "system_cpu_load",
            "about": "How busy the processor is.",
            "period": {"answer": "every"},
        },
        {
            "as": "memory",
            "input": "system_memory",
            "about": "How much memory is used, and how much of it by Mycodo.",
            "period": {"answer": "every"},
        },
        {
            "as": "disk",
            "input": "system_disk",
            "about": "How full the disk or memory card is.",
            "period": {"answer": "every"},
        },
        {
            "as": "fan",
            "input": "fan_speed",
            "about": "How fast the fan turns, with an error when it stands still.",
            "period": {"answer": "every"},
        },
        {
            "as": "power",
            "input": "raspberry_pi_power",
            "about": "Whether a Raspberry Pi gets enough voltage.",
        },
        {
            "as": "uptime",
            "input": "system_uptime",
            "about": "How long the computer has been on.",
            "period": {"answer": "every"},
        },
    ],
    "dashboard": {
        # Three gauges with what belongs to each under it, a column of what has none, and the graphs below
        "widgets": [
            {
                "kind": "gauge",
                "place": [0, 0, 6, 8],
                "name": "CPU temperature",
                "phone": {"position": 1},
                "options": {
                    "measurement": {"measurement": "heat.0"},
                    "style": "arc",
                    "decimals": 1,
                    "show_name": False,
                    "show_measurement": False,
                    "minimum": 20,
                    "maximum": 100,
                    "ranges": [
                        {"from_value": 20, "to_value": 70, "color": "green"},
                        {"from_value": 70, "to_value": 80, "color": "yellow", "name": "Warm"},
                        {"from_value": 80, "to_value": 100, "color": "red", "name": "Hot"},
                    ],
                },
            },
            {
                "kind": "gauge",
                "place": [6, 0, 6, 8],
                "name": "Memory",
                "phone": {"position": 3},
                "options": {
                    "measurement": {"measurement": "memory.1"},
                    "style": "arc",
                    "minimum": 0,
                    "maximum_of": {"measurement": "memory.5"},
                    "show_maximum": True,
                    "show_name": False,
                    "show_measurement": False,
                    "ranges": [
                        {"counted": "part", "to_part": 80, "color": "green"},
                        {"counted": "part", "from_part": 80, "to_part": 90, "color": "yellow"},
                        {"counted": "part", "from_part": 90, "color": "red", "name": "Nearly full"},
                    ],
                },
            },
            {
                "kind": "gauge",
                "place": [12, 0, 6, 8],
                "name": "Disk",
                "phone": {"position": 5},
                "options": {
                    "measurement": {"measurement": "disk.1"},
                    "style": "arc",
                    "minimum": 0,
                    "maximum_of": {"measurement": "disk.3"},
                    "show_maximum": True,
                    "show_name": False,
                    "show_measurement": False,
                    "ranges": [
                        {"counted": "part", "to_part": 80, "color": "green"},
                        {"counted": "part", "from_part": 80, "to_part": 90, "color": "yellow"},
                        {"counted": "part", "from_part": 90, "color": "red", "name": "Nearly full"},
                    ],
                },
            },
            {
                "kind": "measurement",
                "place": [0, 8, 6, 3],
                "phone": {"position": 2},
                "options": {
                    "values": [{"measurement": {"measurement": "load.3"}, "name": "CPU use", "decimals": 0}],
                    "show_time": False,
                },
            },
            {
                "kind": "measurement",
                "place": [6, 8, 6, 3],
                "phone": {"position": 4},
                "options": {
                    "values": [{"measurement": {"measurement": "memory.0"}, "name": "Free memory"}],
                    "show_time": False,
                },
            },
            {
                "kind": "measurement",
                "place": [12, 8, 6, 3],
                "phone": {"position": 6},
                "options": {
                    "values": [{"measurement": {"measurement": "disk.0"}, "name": "Free on the disk"}],
                    "show_time": False,
                },
            },
            {
                "kind": "measurement",
                "place": [18, 0, 6, 5],
                "options": {
                    "show_title": False,
                    "show_time": False,
                    "values": [
                        {"measurement": {"measurement": "uptime.0"}, "name": "Uptime"},
                        {"measurement": {"measurement": "fan.0"}, "name": "Fan", "decimals": 0},
                    ],
                },
            },
            {
                "kind": "history",
                "place": [18, 5, 6, 6],
                "options": {
                    "things": [
                        {
                            "measurement": {"measurement": "power.0"},
                            "name": "Power supply",
                            "on_text": "Too low",
                            "off_text": "All right",
                            "color": "red",
                            "off_color": "green",
                        },
                    ],
                    "length": 30,
                },
            },
            {
                "kind": "graph",
                "place": [0, 11, 12, 11],
                "name": "Thermals",
                "options": {
                    "lines": [
                        {"measurement": {"measurement": "heat.0"}, "name": "CPU temperature"},
                        {"measurement": {"measurement": "fan.0"}, "name": "Fan"},
                    ],
                },
            },
            {
                "kind": "graph",
                "place": [12, 11, 12, 11],
                "name": "Processor and memory",
                "options": {
                    "lines": [
                        {"measurement": {"measurement": "load.3"}, "name": "CPU use"},
                        {"measurement": {"measurement": "memory.4"}, "name": "Memory in use"},
                    ],
                },
            },
        ],
    },
}
