"""The space on a disk of the computer Mycodo runs on."""

import shutil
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
    ],
    "options": [
        {
            "id": "path",
            "type": "text",
            "label": "Folder",
            "default": "/",
            "required": True,
            "max_length": 1000,
            "help": "Any folder on the disk that's meant. / is the one the system is on. For another disk, where "
            "it's mounted: while it isn't, the folder is on the system's disk, and that one is measured.",
        },
    ],
}


class SystemDisk(Input):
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
        return {0: disk.free / 1e9, 1: disk.used / 1e9}
