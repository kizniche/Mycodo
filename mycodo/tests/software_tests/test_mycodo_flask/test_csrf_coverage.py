# coding=utf-8
"""
Every form in the web interface sends its CSRF token, so turning on the check
(Settings > General) refuses nothing that Mycodo's own pages send.

The pages are rendered with an Input, Output, Function, PID, Conditional,
Trigger, Method, Note and one widget of each built-in type added the way the
pages add them, so the per-device forms and widget code are on the pages too.
"""
import logging
import os
import re

import mock
import pytest
from webtest import TestApp
from webtest.forms import Submit

from mycodo.config import INSTALL_DIRECTORY, TestConfig
from mycodo.databases.models import Method, Notes, populate_db
from mycodo.mycodo_client import DaemonControl
from mycodo.mycodo_flask.app import create_app
from mycodo.tests.software_tests.conftest import create_admin_user, login_user

APP_LOGGER = 'mycodo.mycodo_flask.app'
POST_FORM = re.compile(r'<form\b[^>]*method=["\']post["\'][^>]*>(.*?)</form>', re.S | re.I)

# Not rendered: they end the session, restart or shut down the computer, or stream
SKIP_PAGES = {'/logout', '/systemctl/<action>', '/video_feed/<unique_id>', '/settings/pi'}

# Form buttons not pressed by the click-through: they delete things, restart
# services, run upgrades or backups, or send email
NOT_PRESSED = re.compile(r'delete|del$|remove|reset|restart|reboot|shutdown|upgrade|restore|backup'
                         r'|import|install|send|test|clear|deactivate|activate|acquire', re.I)


@pytest.fixture(scope='module')
def site():
    """The web app, logged in as admin, with one of each kind of thing added."""
    app = create_app(config=TestConfig)
    with app.app_context():
        populate_db()
        create_admin_user()
        method_id = Method(name='Test Method', method_type='Date').save().unique_id
        note_id = Notes(name='Test Note', note='note', tags='').save().unique_id

    patches = [
        # Add everything, whatever libraries this computer has
        *[mock.patch(f'mycodo.mycodo_flask.utils.{module}.return_dependencies', return_value=([], True, ''))
          for module in ('utils_input', 'utils_output', 'utils_function', 'utils_dashboard')],
        # No daemon runs in the tests
        mock.patch.object(DaemonControl, 'proxy'),
        mock.patch.object(DaemonControl, 'output_states_all', return_value={}),
        mock.patch('mycodo.mycodo_flask.routes_authentication.login_log'),
    ]
    for patch in patches:
        patch.start()

    web = TestApp(app)
    login_user(web, 'admin', '53CR3t_p4zZW0rD')
    token = re.search(r'name="csrf-token" content="([^"]+)"', web.get('/live').text).group(1)
    headers = {'X-CSRFToken': token}

    # Inputs, Outputs, Functions (incl. PID, Conditional, Trigger) as the pages add them
    for page, select, action, prefixes in (
            ('/input', 'input_type', 'input_add', ('',)),
            ('/output', 'output_type', 'output_add', ('',)),
            ('/function', 'function_type', 'function_add', ('', 'pid', 'conditional', 'trigger'))):
        values = re.findall(rf'<select[^>]*name="{select}"[^>]*>(.*?)</select>', web.get(page).text, re.S)[0]
        options = [value for value in re.findall(r'<option value="([^"]+)"', values) if value]
        for prefix in prefixes:
            value = next(option for option in options if option.startswith(prefix))
            web.post(f'{page}_submit', {select: value, action: '1'}, headers=headers)

    # One widget of each built-in type
    dashboard = web.get('/dashboard').maybe_follow()
    for form_id, form in dashboard.forms.items():
        if str(form_id).startswith('add_widget_form_'):
            form.submit('widget_add')

    ids = {'dashboard_id': dashboard.request.path.rsplit('/', 1)[-1], 'method_id': method_id,
           'unique_id': note_id, 'device': 'BME280'}
    yield app, web, ids
    for patch in patches:
        patch.stop()


def get_page(web, url):
    """The page as HTML, or None for other responses and pages that need root here."""
    try:
        page = web.get(url, expect_errors=True).maybe_follow()
    except Exception:  # e.g. system commands run as the mycodo user (test_routes.py checks pages)
        return None
    if page.status_code != 200 or 'html' not in (page.content_type or ''):
        return None
    return page


def pages(app, ids):
    urls = []
    for rule in app.url_map.iter_rules():
        if ('GET' not in rule.methods or rule.endpoint.endswith('static') or rule.rule in SKIP_PAGES
                or rule.rule.startswith('/api/')):
            continue
        if rule.arguments and not set(rule.arguments) <= set(ids):
            continue
        urls.append(re.sub(r'<(?:[a-z]+:)?([a-z_]+)>', lambda m: ids[m.group(1)], rule.rule))
    return sorted(set(urls))


def test_things_were_added(site):
    _, web, _ = site
    for page, marker in (('/input', 'input_id'), ('/output', 'output_id'), ('/function', 'function_id')):
        assert marker in web.get(page).text, page
    assert web.get('/dashboard').maybe_follow().text.count('class="grid-stack-item') > 10


def test_every_post_form_has_a_token(site):
    app, web, ids = site
    missing = []
    for url in pages(app, ids):
        page = get_page(web, url)
        if page is None:
            continue
        for form in POST_FORM.findall(page.text):
            if 'name="csrf_token"' not in form:
                start = ' '.join(form.split())[:150]
                missing.append(f"{url}: {start}")
    assert not missing, "POST forms without a CSRF token:\n" + "\n".join(missing)


def test_no_requests_bypass_the_jquery_token_hook():
    """The layout adds the token to jQuery requests; other ways of posting would need it by hand."""
    folders = ['mycodo/mycodo_flask/templates', 'mycodo/inputs', 'mycodo/outputs', 'mycodo/functions',
               'mycodo/actions', 'mycodo/widgets']
    found = []
    for folder in folders:
        for path, _, files in os.walk(os.path.join(INSTALL_DIRECTORY, folder)):
            for name in files:
                if not name.endswith(('.html', '.py', '.js')):
                    continue
                with open(os.path.join(path, name), encoding='utf-8', errors='ignore') as f:
                    text = f.read()
                for pattern in ('fetch(', 'new XMLHttpRequest', 'sendBeacon('):
                    if pattern in text:
                        found.append(f'{os.path.join(path, name)}: {pattern}')
    assert not found, "Requests that don't go through jQuery:\n" + "\n".join(found)


def test_forms_submit_with_their_token(site, caplog):
    """The click-through: each page's forms, submitted as the browser would, aren't refused."""
    app, web, ids = site
    refused, submitted = [], []
    with caplog.at_level(logging.WARNING, logger=APP_LOGGER):
        for url in pages(app, ids):
            if url.startswith(('/admin/', '/settings/users', '/remote')):
                continue  # backups, upgrades, dependency installs, user accounts
            page = get_page(web, url)
            if page is None:
                continue
            for form in page.forms.values():
                if form.method.lower() != 'post':
                    continue
                buttons = [name for name, fields in form.fields.items()
                           if name and any(isinstance(field, Submit) for field in fields)
                           and not NOT_PRESSED.search(name)]
                if not buttons:
                    continue
                try:
                    response = form.submit(buttons[0], expect_errors=True)
                except Exception:  # an error in the page's code, not a missing token
                    continue
                submitted.append(f'{url} {buttons[0]}')
                if response.status_code == 400 and 'security token' in response.text:
                    refused.append(f'{url} ({buttons[0]})')
    warnings = [r.getMessage() for r in caplog.records
                if 'CSRF check failed' in r.getMessage() or r.getMessage().startswith('Refused')]
    assert len(submitted) >= 20, submitted  # the click-through really pressed buttons
    assert not refused and not warnings, "\n".join(refused + warnings)
