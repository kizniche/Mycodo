# coding=utf-8
"""Tests for the log-only CSRF check and the token in pages."""
import logging
import re

import mock
import pytest

from mycodo.tests.software_tests.conftest import login_user

APP_LOGGER = 'mycodo.mycodo_flask.app'


@pytest.fixture()
def admin(testapp):
    with mock.patch('mycodo.mycodo_flask.routes_authentication.login_log'):
        login_user(testapp, 'admin', '53CR3t_p4zZW0rD')
    return testapp


def page_token(testapp, url='/logview'):
    match = re.search(r'<meta name="csrf-token" content="([^"]+)">', testapp.get(url).text)
    assert match, f"No csrf-token meta tag on {url}"
    return match.group(1)


def csrf_warnings(caplog):
    return [r.getMessage() for r in caplog.records if 'CSRF check failed' in r.getMessage()]


def test_post_without_token_is_logged_but_not_refused(admin, caplog):
    with caplog.at_level(logging.WARNING, logger=APP_LOGGER):
        response = admin.post('/logview', {'log': 'log_daemon', 'lines': '5'})
    assert response.status_code == 200
    assert csrf_warnings(caplog) == [
        "CSRF check failed for POST /logview: The CSRF token is missing. "
        "This request will be refused in a future version."]


def test_post_with_token_in_form_is_not_logged(admin, caplog):
    token = page_token(admin)
    with caplog.at_level(logging.WARNING, logger=APP_LOGGER):
        admin.post('/logview', {'log': 'log_daemon', 'lines': '5', 'csrf_token': token})
    assert csrf_warnings(caplog) == []


def test_post_with_token_in_header_is_not_logged(admin, caplog):
    token = page_token(admin)
    with caplog.at_level(logging.WARNING, logger=APP_LOGGER):
        admin.post('/logview', {'log': 'log_daemon', 'lines': '5'}, headers={'X-CSRFToken': token})
    assert csrf_warnings(caplog) == []


def test_wrong_token_is_logged(admin, caplog):
    with caplog.at_level(logging.WARNING, logger=APP_LOGGER):
        admin.post('/logview', {'log': 'log_daemon', 'lines': '5', 'csrf_token': 'wrong'})
    assert len(csrf_warnings(caplog)) == 1


def test_api_and_get_are_not_checked(admin, caplog):
    with caplog.at_level(logging.WARNING, logger=APP_LOGGER):
        admin.get('/logview')
        admin.post('/api/settings/users', expect_errors=True)
    assert csrf_warnings(caplog) == []


def test_pages_have_the_token_for_javascript(admin):
    for url in ('/live', '/dashboard', '/input', '/output', '/function', '/settings/general'):
        response = admin.get(url).maybe_follow()
        assert 'name="csrf-token"' in response.text, url
        assert 'X-CSRFToken' in response.text, url


@pytest.mark.parametrize('url', ['/forgot_password', '/admin/backup'])
def test_forms_without_flask_wtf_token_have_one(admin, url):
    response = admin.get(url).maybe_follow()
    assert re.search(r'<input type="hidden" name="csrf_token" value="[^"]+">', response.text), url


@pytest.mark.parametrize('url', ['/live', '/dashboard', '/input', '/output', '/function',
                                 '/settings/general', '/admin/backup', '/notes', '/export'])
def test_every_post_form_has_a_token(admin, url):
    page = admin.get(url).maybe_follow().text
    forms = re.findall(r'<form[^>]*method=["\']post["\'][^>]*>(.*?)</form>', page, re.S | re.I)
    assert forms, url
    for form in forms:
        assert 'name="csrf_token"' in form, f"{url}: POST form without a token: {form[:200]}"


def test_login_pages_forms_have_a_token(testapp):
    for url in ('/login_password',):
        page = testapp.get(url).text
        for form in re.findall(r'<form[^>]*method=["\']post["\'][^>]*>(.*?)</form>', page, re.S | re.I):
            assert 'name="csrf_token"' in form, url
