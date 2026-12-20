"""The files the pages load: Mycodo's own, and the ones kept from other projects."""

import hashlib
import re
from pathlib import Path

VENDOR = Path(__file__).parents[2] / "mycodo/web/static/vendor"


def test_files_from_other_projects_are_as_they_were_published():
    """Each one is listed with its version, where it's from and its hash, and hasn't been changed since."""
    listed = dict(
        re.findall(r"^\| `([^`]+)` \|.*\| `([0-9a-f]{64})` \|$", (VENDOR / "README.md").read_text("utf-8"), re.M)
    )
    files = sorted(file.name for file in VENDOR.iterdir() if file.name != "README.md")
    assert files == sorted(listed) and files
    for name, expected in listed.items():
        assert hashlib.sha256((VENDOR / name).read_bytes()).hexdigest() == expected, name
