# coding=utf-8
"""Tests for backup page input checks, client IP detection, the login limit and the daemon bind address."""
import importlib
import os

import mock
import pytest
from webtest import TestApp

from mycodo.config import TestConfig
from mycodo.databases.models import populate_db
from mycodo.mycodo_flask.app import create_app
from mycodo.tests.software_tests.conftest import (create_admin_user,
                                                  login_user)

ADMIN_PASSWORD = '53CR3t_p4zZW0rD'


# ---------------------------------------------------------------------------
# Backup page
# ---------------------------------------------------------------------------

@pytest.fixture()
def backup_dir(tmp_path):
    """A backup folder with one real backup."""
    (tmp_path / "Mycodo-backup-2026-01-01_00-00-00-8.17.0").mkdir()
    (tmp_path / "Mycodo-backup-2026-01-01_00-00-00-8.17.0" / "file.txt").write_text("backup")
    return tmp_path


@pytest.fixture()
def admin(testapp, backup_dir):
    with mock.patch('mycodo.mycodo_flask.routes_authentication.login_log'):
        login_user(testapp, 'admin', ADMIN_PASSWORD)
    with mock.patch('mycodo.mycodo_flask.routes_admin.BACKUP_PATH', str(backup_dir)), \
            mock.patch('mycodo.mycodo_flask.routes_admin.os.path.isdir', return_value=True), \
            mock.patch('mycodo.mycodo_flask.routes_admin.subprocess.Popen') as popen:
        yield testapp, popen, backup_dir


def submit(testapp, button, selected_dir='', full_path=''):
    page = testapp.get('/admin/backup')
    csrf = next((form['csrf_token'].value for form in page.forms.values() if 'csrf_token' in form.fields), '')
    return testapp.post('/admin/backup', {
        'csrf_token': csrf,
        button: button.capitalize(),
        'selected_dir': selected_dir,
        'full_path': full_path,
    }).maybe_follow()


@pytest.mark.parametrize('name', [
    '2026-01-01_00-00-00-8.17.0; touch /tmp/x',
    '../../etc',
    'not-a-backup',
])
def test_delete_refuses_unknown_backup(admin, name):
    testapp, popen, _ = admin
    response = submit(testapp, 'delete', selected_dir=name)
    popen.assert_not_called()
    assert b"Backup not found" in response.body


def test_delete_runs_wrapper_without_shell(admin):
    testapp, popen, _ = admin
    submit(testapp, 'delete', selected_dir='2026-01-01_00-00-00-8.17.0')
    popen.assert_called_once()
    args, kwargs = popen.call_args
    assert isinstance(args[0], list)
    assert args[0][1:] == ['backup-delete', '2026-01-01_00-00-00-8.17.0']
    assert not kwargs.get('shell')


@pytest.mark.parametrize('path', ['/etc', '/var/Mycodo-backups/../../etc'])
def test_restore_refuses_unknown_path(admin, path):
    testapp, popen, _ = admin
    response = submit(testapp, 'restore', full_path=path)
    popen.assert_not_called()
    assert b"Backup not found" in response.body


def test_restore_accepts_real_backup(admin):
    testapp, popen, backup_dir = admin
    path = os.path.join(str(backup_dir), 'Mycodo-backup-2026-01-01_00-00-00-8.17.0')
    submit(testapp, 'restore', full_path=path)
    popen.assert_called_once()


@pytest.mark.parametrize('name', ['../../etc', 'not-a-backup'])
def test_download_refuses_unknown_backup(admin, name):
    testapp, _, _ = admin
    response = submit(testapp, 'download', selected_dir=name)
    assert response.content_type != 'application/zip'
    assert b"Backup not found" in response.body


# ---------------------------------------------------------------------------
# Client IP address
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('environ, expected', [
    ({'HTTP_X_REAL_IP': '192.168.1.20', 'HTTP_X_FORWARDED_FOR': '1.2.3.4, 192.168.1.20',
      'REMOTE_ADDR': ''}, '192.168.1.20'),
    ({'HTTP_X_FORWARDED_FOR': '1.2.3.4', 'REMOTE_ADDR': '192.168.1.30'}, '192.168.1.30'),
    ({}, 'unknown address'),
])
def test_get_ip_address(app, environ, expected):
    from mycodo.mycodo_flask.utils.utils_general import get_ip_address
    with app.test_request_context('/', environ_base=environ):
        if 'REMOTE_ADDR' not in environ:
            from flask import request
            request.environ.pop('REMOTE_ADDR', None)
        assert get_ip_address() == expected


# ---------------------------------------------------------------------------
# Login limit
# ---------------------------------------------------------------------------

class RateLimitedConfig(TestConfig):
    RATELIMIT_ENABLED = True


@pytest.mark.parametrize('method, url, data', [
    ('POST', '/login_password', {'mycodo_username': 'admin', 'mycodo_password': 'wrong'}),
    # Remote Admin checks a password (newremote) or a password hash (remote_login)
    ('GET', '/newremote/?user=admin&passw=wrong', None),
    ('POST', '/remote_login', {'username': 'admin', 'password_hash': 'wrong'}),
])
def test_login_form_is_rate_limited(method, url, data):
    app = create_app(config=RateLimitedConfig)
    with app.app_context():
        populate_db()
        create_admin_user()
    # Uses its own app, because rate limiting is turned off in the shared test config
    client = TestApp(app)
    statuses = []
    with mock.patch('mycodo.mycodo_flask.routes_authentication.login_log'):
        for _ in range(22):
            send = client.post if method == 'POST' else client.get
            response = send(
                url, data, extra_environ={'HTTP_X_REAL_IP': '203.0.113.9'},
                expect_errors=True)
            statuses.append(response.status_code)
    assert 429 not in statuses[:20], statuses
    assert statuses[-1] == 429, statuses


# ---------------------------------------------------------------------------
# Daemon bind address
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('docker, expected', [(False, '127.0.0.1'), (True, '0.0.0.0')])
def test_pyro_bind_host(monkeypatch, docker, expected):
    import mycodo.config as config
    monkeypatch.setenv('DOCKER_CONTAINER', 'TRUE' if docker else 'FALSE')
    try:
        reloaded = importlib.reload(config)
        assert reloaded.PYRO_BIND_HOST == expected
    finally:
        monkeypatch.delenv('DOCKER_CONTAINER', raising=False)
        importlib.reload(config)
