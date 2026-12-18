"""The version and the mycodo-admin entry point."""

import subprocess
import sys

from packaging.version import Version

import mycodo
from mycodo.admin.cli import main


def test_version_is_mycodo_9_and_pep440():
    version = Version(mycodo.__version__)
    assert version.major == 9
    assert str(version) == mycodo.__version__


def test_admin_version_command(capsys):
    assert main(["version"]) == 0
    assert capsys.readouterr().out.strip() == mycodo.__version__


def test_admin_without_a_command_shows_help(capsys):
    assert main([]) == 2
    assert "mycodo-admin" in capsys.readouterr().out


def test_admin_runs_as_a_module():
    result = subprocess.run(
        [sys.executable, "-m", "mycodo.admin.cli", "--version"],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == f"Mycodo {mycodo.__version__}"
