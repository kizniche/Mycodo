"""The space on a disk of the computer Mycodo runs on."""

import re
import shutil
from pathlib import Path
from typing import Any

from mycodo.module import Input, InputModule, ModuleError

MODULE: InputModule = {
    "kind": "input",
    "id": "system_disk",
    "name": "Disk space",
    "manufacturer": "Linux",
    "description": "How much space is free on a disk or memory card, and how much is used.",
    "interfaces": ["none"],
    "period": 3600,
    "measurements": [
        {"channel": 0, "kind": "disk_space", "unit": "gigabyte", "name": "Free"},
        {"channel": 1, "kind": "disk_space", "unit": "gigabyte", "name": "Used"},
        {
            "channel": 2,
            "kind": "disk_use",
            "unit": "percent",
            "name": "In use",
            "help": "Of the space that can be used: Linux keeps a part of some disks for itself.",
        },
        {
            "channel": 3,
            "kind": "disk_space",
            "unit": "gigabyte",
            "name": "Total",
            "help": "All that can be used: what's used and what's free.",
        },
    ],
    "options": [
        {
            "id": "path",
            "type": "text",
            "label": "Folder",
            "default": "/",
            "required": True,
            "max_length": 1000,
            "finds": True,
            "help": "Any folder on the disk that's meant. / is the one the system is on. For another disk, where "
            "it's mounted: while it isn't, the folder is on the system's disk, and that one is measured.",
        },
    ],
}


MOUNTS = Path("/proc/mounts")


class SystemDisk(Input):
    @classmethod
    def find(cls, option: str) -> list[tuple[str, str]]:
        """Where each disk is mounted first: a disk can be at several places."""
        try:
            lines = [line.split() for line in MOUNTS.read_text().splitlines()]
        except OSError as error:
            raise ModuleError(f"Linux doesn't say which disks there are: {error}") from None
        found: dict[str, tuple[str, str]] = {}
        for disk, folder, kind, *_ in sorted((line for line in lines if len(line) > 2), key=lambda line: len(line[1])):
            if disk.startswith("/dev/") and not disk.startswith("/dev/loop") and disk not in found:
                # A space in a name is written as a backslash and 040 there
                path = re.sub(r"\\([0-7]{3})", lambda code: chr(int(code[1], 8)), folder)
                try:
                    size = shutil.disk_usage(path).total / 1e9
                except OSError:
                    continue
                found[disk] = (path, f"{path} ({size:.0f} GB, {kind})")
        return list(found.values())

    @classmethod
    def validate(cls, options: Any) -> None:
        if options.path and not options.path.strip().startswith("/"):
            raise ModuleError("The folder has to be given from the beginning, such as /mnt/usb")

    def measure(self) -> dict[int, float]:
        folder = self.options.path.strip()
        try:
            disk = shutil.disk_usage(folder)
        except FileNotFoundError:
            raise ModuleError(f"There's no folder {folder}") from None
        except (OSError, ValueError) as error:
            raise ModuleError(f"The disk of {folder} can't be looked at: {error}") from None
        values = {0: disk.free / 1e9, 1: disk.used / 1e9, 3: (disk.used + disk.free) / 1e9}
        if disk.used + disk.free:
            values[2] = 100 * disk.used / (disk.used + disk.free)
        return values
