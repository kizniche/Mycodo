# coding=utf-8
"""
API keys and password reset codes are stored hashed: the key is shown once, when it's
generated, and the reset code only goes out by email or file.
"""
import base64
import hashlib
import re
from types import SimpleNamespace

import bcrypt
import mock
import pytest
from webtest import TestApp

from mycodo.config import TestConfig
from mycodo.databases.models import User, populate_db
from mycodo.mycodo_flask import routes_password_reset
from mycodo.mycodo_flask.app import create_app
from mycodo.mycodo_flask.utils import utils_settings
from mycodo.tests.software_tests.conftest import (create_admin_user,
                                                  create_guest_user,
                                                  login_user)

PASSWORD = '53CR3t_p4zZW0rD'
API = {'Accept': 'application/vnd.mycodo.v1+json'}


@pytest.fixture()
def testapp():
    """
    The web app, without conftest's request context: with it, all requests share
    flask.g, where Flask-Login keeps the user the first API key logged in.
    """
    app = create_app(config=TestConfig)
    with app.app_context():
        populate_db()
        create_admin_user()
        create_guest_user()
    return TestApp(app)


@mock.patch('mycodo.mycodo_flask.routes_authentication.login_log')
def test_generated_api_key_is_stored_hashed_and_shown_once(_, testapp):
    with testapp.app.app_context():
        admin = User.query.filter_by(name='admin').first()
        messages, api_key = utils_settings.generate_api_key(SimpleNamespace(user_id=SimpleNamespace(data=admin.unique_id)))
        assert not messages['error']
        stored = User.query.filter_by(name='admin').first().api_key
    assert stored == hashlib.sha256(base64.b64decode(api_key)).digest()

    # The new key logs in; the old one doesn't any more
    assert testapp.get('/api/settings/inputs', headers={**API, 'X-API-KEY': api_key}).status_code == 200
    testapp.reset()
    old = testapp.get('/api/settings/inputs', headers={**API, 'X-API-KEY': base64.b64encode(b'secret_admin_api_key')},
                      expect_errors=True)
    assert old.status_code in (401, 403)

    # The users page says a key is set, without showing it or its hash
    login_user(testapp, 'admin', PASSWORD)
    page = testapp.get('/settings/users').text
    assert 'API key set (shown only when generated)' in page
    assert api_key not in page and base64.b64encode(stored).decode() not in page


@mock.patch('mycodo.mycodo_flask.routes_authentication.login_log')
def test_password_reset_code_is_stored_hashed_and_works_once(_, testapp, tmp_path, monkeypatch):
    monkeypatch.setattr(routes_password_reset, 'INSTALL_DIRECTORY', str(tmp_path))

    form = testapp.get('/forgot_password').form
    form['username'] = 'admin'
    form['reset_method'] = 'file'
    form.submit('submit')
    code = re.search(r'\n\n([A-Za-z0-9]{30})\n', (tmp_path / 'password_reset.txt').read_text()).group(1)
    with testapp.app.app_context():
        assert User.query.filter_by(name='admin').first().password_reset_code == hashlib.sha256(code.encode()).hexdigest()

    def reset(reset_code, password):
        form = testapp.get('/reset_password').form
        form['password_reset_code'] = reset_code
        form['password'] = password
        form['password_repeat'] = password
        return form.submit('submit')

    assert reset('wrong' + code[5:], 'NewPassword1!').status_code == 200  # stays on the page
    assert reset(code, 'NewPassword1!').status_code == 302  # to the login page
    with testapp.app.app_context():
        admin = User.query.filter_by(name='admin').first()
        password_hash = admin.password_hash
        if isinstance(password_hash, str):
            password_hash = password_hash.encode()
        assert bcrypt.checkpw(b'NewPassword1!', password_hash)
        assert admin.password_reset_code is None
    assert reset(code, 'AnotherOne2!').status_code == 200  # used up
