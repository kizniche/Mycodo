# coding=utf-8
"""
Modules whose dependencies the last upgrade couldn't install: the Upgrade and
Dependencies pages list them until they're installed, and never while an
upgrade is running.
"""
import json

import mock
import pytest

from mycodo.mycodo_flask.utils import utils_general
from mycodo.tests.software_tests.conftest import login_user


@pytest.fixture()
def status_files(tmp_path, monkeypatch):
    upgrade = tmp_path / '.upgrade'
    failures = tmp_path / '.upgrade_dependency_failures'
    upgrade.write_text('0')
    monkeypatch.setattr(utils_general, 'UPGRADE_INIT_FILE', str(upgrade))
    monkeypatch.setattr(utils_general, 'UPGRADE_DEPENDENCY_FAILURES_FILE', str(failures))
    return upgrade, failures


def still_missing(*devices):
    """return_dependencies() that reports the given devices' packages as unmet."""
    def fake(device):
        unmet = [('bme680', 'pip-pypi bme680', 'pip-pypi', 'bme680')] if device in devices else []
        return unmet, not unmet, ''
    return mock.patch.object(utils_general, 'return_dependencies', side_effect=fake)


def test_no_file_no_failures(status_files):
    assert utils_general.upgrade_dependency_failures() == {}


def test_lists_modules_still_missing_their_dependencies(status_files):
    _, failures = status_files
    failures.write_text(json.dumps({'BME680': ['bme680'], 'MH_Z19': ['pyserial']}))

    with still_missing('BME680'):  # MH_Z19's were installed since
        assert utils_general.upgrade_dependency_failures() == {'BME680': ['bme680']}


def test_nothing_while_an_upgrade_runs(status_files):
    upgrade, failures = status_files
    failures.write_text(json.dumps({'BME680': ['bme680']}))
    upgrade.write_text('1')

    with still_missing('BME680'):
        assert utils_general.upgrade_dependency_failures() == {}


@mock.patch('mycodo.mycodo_flask.routes_authentication.login_log')
def test_upgrade_and_dependencies_pages_show_them(_, testapp, status_files):
    _, failures = status_files
    failures.write_text(json.dumps({'BME680': ['bme680']}))
    login_user(testapp, 'admin', '53CR3t_p4zZW0rD')

    with still_missing('BME680'), \
            mock.patch('mycodo.mycodo_flask.routes_admin.internet', return_value=False):
        for url in ('/admin/upgrade', '/admin/dependencies/0'):
            page = testapp.get(url).maybe_follow().text
            assert 'The last upgrade could not install the libraries' in page, url
            assert '<li>BME680 (bme680)</li>' in page, url
            # One sentence for translators, not "Install them on the" + "Dependencies" + "page"
            assert '<a href="/admin/dependencies">Install them on the Dependencies page.</a>' in page, url
