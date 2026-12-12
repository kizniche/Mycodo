# coding=utf-8
"""
Upgrades stay within the installed major version: once Mycodo 9 is released, 8.x
installs are offered newer 8.x releases, and only a link to 9 (a new install).
"""
import json
import os
import subprocess
import sys

import mock
import pytest

from mycodo.config import INSTALL_DIRECTORY, UPGRADE_BRANCH
from mycodo.utils import github_release_info as releases


def release_check(installed, tags):
    """What the upgrade check finds with these release tags on GitHub."""
    response = mock.Mock()
    response.read.return_value = json.dumps([{'ref': f'refs/tags/v{tag}'} for tag in tags]).encode()
    with mock.patch.object(releases, 'urlopen', return_value=response), \
            mock.patch.object(releases, 'MYCODO_VERSION', installed):
        check = releases.MycodoRelease()
        upgrade_exists, versions, _, _, errors = check.github_upgrade_exists()
        return upgrade_exists, versions, check.newer_major_release(), errors


@pytest.mark.parametrize('tags, upgrade_exists, newer_major', [
    (['8.19.0', '8.20.0'], False, None),
    (['8.19.0', '8.20.0', '8.20.1'], True, None),
    # Before, the first character of 9.0.0 made an upgrade available forever
    (['8.20.0', '9.0.0'], False, '9.0.0'),
    (['8.20.0', '8.20.1', '9.0.0', '9.1.0'], True, '9.1.0'),
    # Pre-release tags aren't releases (and their suffix broke sorting), in GitHub's alphabetical order
    (['8.20.0', '9.0.0-beta.1'], False, None),
    (['8.20.0', '8.20.1-rc1', '9.0.0', '9.0.0-beta.1', '9.1.0'], False, '9.1.0'),
])
def test_upgrades_stay_within_the_major_version(tags, upgrade_exists, newer_major):
    with mock.patch.object(releases.logger, 'exception') as logged:
        found, versions, newer, errors = release_check('8.20.0', tags)
    assert (found, newer, errors) == (upgrade_exists, newer_major, [])
    assert all(version.startswith('8.') and '-' not in version for version in versions)
    logged.assert_not_called()


def test_no_tags():
    found, _, newer, errors = release_check('8.20.0', [])
    assert (found, newer) == (False, None)
    assert errors


def test_branch_for_an_upgrade_to_master():
    """upgrade_download.sh reads the branch to download from github_release_info.py -b."""
    script = os.path.join(INSTALL_DIRECTORY, 'mycodo', 'utils', 'github_release_info.py')
    output = subprocess.run([sys.executable, script, '-b'], capture_output=True, text=True, timeout=60)
    assert output.stdout.strip() == UPGRADE_BRANCH
