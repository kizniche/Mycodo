"""The memory of the computer Mycodo runs on."""

from pathlib import Path

from mycodo.module import Input, InputModule, ModuleError

MODULE: InputModule = {
    "kind": "input",
    "id": "system_memory",
    "name": "Memory",
    "manufacturer": "Linux",
    "description": "How much memory (RAM) the computer Mycodo runs on has left, and how much Mycodo itself takes: "
    "its daemon and its web server.",
    "interfaces": ["none"],
    "period": 300,
    "measurements": [
        {
            "channel": 0,
            "kind": "memory",
            "unit": "megabyte",
            "name": "Available",
            "help": "What programs can still get, with what Linux only uses to keep files at hand and gives back.",
        },
        {
            "channel": 1,
            "kind": "memory",
            "unit": "megabyte",
            "name": "Used",
            "help": "All the memory there is, without what's available.",
        },
        {
            "channel": 2,
            "kind": "memory",
            "unit": "megabyte",
            "name": "Mycodo's daemon",
            "help": "The part of Mycodo that reads, switches and runs Functions. The processes of users' modules are "
            "programs of their own, and not in it.",
        },
        {
            "channel": 3,
            "kind": "memory",
            "unit": "megabyte",
            "name": "Mycodo's web server",
            "help": "The part of Mycodo that makes its pages. There's no value while it isn't running.",
        },
        {
            "channel": 4,
            "kind": "memory_use",
            "unit": "percent",
            "name": "In use",
            "help": "What's used, of all the memory there is.",
        },
        {"channel": 5, "kind": "memory", "unit": "megabyte", "name": "Total", "help": "All the memory there is."},
    ],
}

PROC = Path("/proc")


class SystemMemory(Input):
    def measure(self) -> dict[int, float]:
        everything = _sizes(PROC / "meminfo")
        try:
            available = everything["MemAvailable"]
            used = everything["MemTotal"] - available
            daemon = _sizes(PROC / "self" / "status")["VmRSS"]
        except KeyError as missing:
            raise ModuleError(f"Linux doesn't say how much memory there is: no {missing.args[0]}") from None
        found = {0: available, 1: used, 2: daemon, 4: 100 * used / everything["MemTotal"], 5: everything["MemTotal"]}
        if (web := _web_server()) is not None:
            found[3] = web
        return found


def _web_server() -> float | None:
    """The memory of Mycodo's web server, a program of its own. None when it isn't there."""
    sizes = []
    for process in PROC.glob("[0-9]*"):
        try:
            # Its interpreter comes first, then the program: only what runs under that name, whatever it's given
            command = (process / "cmdline").read_bytes().split(b"\0")[:2]
            if any(word.rsplit(b"/", 1)[-1] == b"mycodo-web" for word in command):
                sizes.append(_sizes(process / "status")["VmRSS"])
        except (OSError, KeyError, ModuleError):
            # It ended meanwhile, or it's another user's
            continue
    return sum(sizes) if sizes else None


def _sizes(file: Path) -> dict[str, float]:
    """The sizes in one of Linux's lists, in megabytes, by name. Their "kB" are 1024 bytes."""
    try:
        lines = file.read_text().splitlines()
    except OSError as error:
        raise ModuleError(f"{file} can't be read: {error}") from None
    sizes = {}
    for line in lines:
        name, _, value = line.partition(":")
        words = value.split()
        if len(words) == 2 and words[1] == "kB" and words[0].isdigit():
            sizes[name] = int(words[0]) * 1024 / 1e6
    return sizes
