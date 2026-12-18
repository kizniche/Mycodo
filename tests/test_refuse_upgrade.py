"""
mycodo/scripts/upgrade_install.sh refuses to upgrade Mycodo 8 and older to Mycodo 9.

Mycodo 8.19 and older download the master branch when upgrading to the development version
(and the 9.x releases once they're published) and run this file from the download before
changing anything. It has to stay at this path in master and in every 9.x release.
"""

import os
import shutil
import subprocess

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(REPO, "mycodo", "scripts")


def run(command, **kwargs):
    return subprocess.run(command, capture_output=True, text=True, timeout=120, **kwargs)


def refuse_upgrade(tmp_path, download, root_link_to=None):
    """Run the refusal from a copy in a download folder, with Mycodo 8.19.0 installed in
    tmp_path/opt/Mycodo (or root_link_to). Never the real /var/mycodo-root."""
    install = tmp_path / "opt" / "Mycodo"
    (install / "mycodo").mkdir(parents=True, exist_ok=True)
    (install / "mycodo" / "config.py").write_text("MYCODO_VERSION = '8.19.0'\n")
    (install / ".upgrade").write_text("1")
    (download / "mycodo" / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copy(os.path.join(SCRIPTS, "upgrade_install.sh"), download / "mycodo" / "scripts")
    root_link = tmp_path / "mycodo-root"
    root_link.symlink_to(root_link_to or install)
    result = run(["bash", "-c", f"""
        source {download}/mycodo/scripts/upgrade_install.sh
        ROOT_LINK={root_link}
        refuse_upgrade
    """])
    return result, install


def test_an_upgrade_from_8_is_refused_and_changes_nothing(tmp_path):
    """8.19 and older download master to /tmp and run this file from it."""
    download = tmp_path / "tmp" / "Mycodo-master"
    result, install = refuse_upgrade(tmp_path, download)

    assert result.returncode == 1
    assert "Mycodo 9 is a new install, not an upgrade" in result.stdout
    assert "Nothing was changed: Mycodo 8.19.0 is still installed and running." in result.stdout
    assert f"FORCE_UPGRADE_MASTER = True in {install}/mycodo/config.py" in result.stdout
    assert f"Delete {install}/.upgrade" in result.stdout
    assert (install / ".upgrade").read_text().strip() == "2"
    assert (install / "mycodo" / "config.py").read_text() == "MYCODO_VERSION = '8.19.0'\n"
    assert sorted(os.listdir(install)) == [".upgrade", "mycodo"]
    # Left in /tmp, like any download that fails a check: cleared at boot, replaced by the next one
    assert download.exists()


def test_a_download_next_to_the_install_is_removed(tmp_path):
    """8.20 and later download to Mycodo-upgrade next to the install, which isn't cleared at boot."""
    download = tmp_path / "opt" / "Mycodo-upgrade"
    result, install = refuse_upgrade(tmp_path, download)

    assert result.returncode == 1
    assert not download.exists()
    assert (install / "mycodo" / "config.py").exists()
    assert (install / ".upgrade").read_text().strip() == "2"


def test_the_installed_version_is_never_changed(tmp_path):
    """Run from the installed version itself (even named Mycodo-upgrade): nothing changes."""
    installed = tmp_path / "opt" / "Mycodo-upgrade"
    (installed / "mycodo").mkdir(parents=True)
    (installed / ".upgrade").write_text("0")
    result, _ = refuse_upgrade(tmp_path, installed, root_link_to=installed)

    assert result.returncode == 1
    assert "Cannot perform upgrade to the Mycodo instance already installed" in result.stdout
    assert "Mycodo 9 is a new install" not in result.stdout
    assert (installed / ".upgrade").read_text() == "0"
    assert (installed / "mycodo" / "scripts" / "upgrade_install.sh").exists()
