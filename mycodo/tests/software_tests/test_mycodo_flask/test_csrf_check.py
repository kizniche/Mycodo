# coding=utf-8
"""Tests for the CSRF check (Settings > General: Refuse Forms Without a Security Token) and the token in pages."""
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
    return [r.getMessage() for r in caplog.records
            if 'CSRF check failed' in r.getMessage() or r.getMessage().startswith('Refused')]


def set_enforce(enforce):
    from mycodo.databases.models import Misc
    misc = Misc.query.first()
    misc.csrf_enforce = enforce
    misc.save()


def test_post_without_token_is_refused(admin, caplog):
    """On by default."""
    with caplog.at_level(logging.WARNING, logger=APP_LOGGER):
        response = admin.post('/logview', {'log': 'log_daemon', 'lines': '5'}, expect_errors=True)
    assert response.status_code == 400
    assert 'submitted without its security token' in response.text
    assert csrf_warnings(caplog) == [
        "Refused POST /logview: The CSRF token is missing. "
        "(Settings > General: Refuse Forms Without a Security Token)"]


def test_post_without_token_is_only_logged_when_turned_off(admin, caplog):
    set_enforce(False)
    with caplog.at_level(logging.WARNING, logger=APP_LOGGER):
        response = admin.post('/logview', {'log': 'log_daemon', 'lines': '5'})
    assert response.status_code == 200
    assert csrf_warnings(caplog) == ["CSRF check failed for POST /logview: The CSRF token is missing."]


def test_logged_out_requests_are_not_checked(testapp, caplog):
    """A forged request needs a logged-in browser; the login forms check their own token."""
    with caplog.at_level(logging.WARNING, logger=APP_LOGGER):
        response = testapp.post('/logview', {'log': 'log_daemon'}, expect_errors=True)
    assert response.status_code == 302  # to the login page
    assert csrf_warnings(caplog) == []


def test_setting_is_on_the_general_settings_page(admin):
    page = admin.get('/settings/general').text
    assert 'Refuse Forms Without a Security Token' in page
    assert re.search(r'<input[^>]*checked[^>]*name="csrf_enforce"|<input[^>]*name="csrf_enforce"[^>]*checked', page)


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


def test_wrong_token_is_refused(admin, caplog):
    with caplog.at_level(logging.WARNING, logger=APP_LOGGER):
        response = admin.post('/logview', {'log': 'log_daemon', 'lines': '5', 'csrf_token': 'wrong'},
                              expect_errors=True)
    assert response.status_code == 400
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
