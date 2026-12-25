# coding=utf-8
"""
Every route of the web interface, for each kind of user.

The routes come from the app itself, so new routes are tested automatically:
- not logged in, only the public routes answer; everything else redirects to
  the login page or refuses;
- logged in, no page fails with a server error, for any default role;
- pages that need a permission are only shown to roles that have it.

Each user gets its own app context per request (no shared request context, as
in conftest's app fixture), so one user's login can't leak into another's.
"""
import re

import mock
import pytest
from webtest import TestApp

from mycodo.config import TestConfig
from mycodo.databases.models import (SMTP, Dashboard, DisplayOrder, Method,
                                     Misc, Notes, Role, populate_db)
from mycodo.mycodo_client import DaemonControl
from mycodo.mycodo_flask.app import create_app
from mycodo.tests.software_tests.conftest import (create_admin_user,
                                                  create_guest_user,
                                                  login_user)
from mycodo.tests.software_tests.factories import UserFactory

PASSWORD = '53CR3t_p4zZW0rD'
ROLES = ('admin', 'editor', 'monitor', 'guest', 'kiosk')

# Routes anyone can open: logging in, resetting a password, static files and
# the API documentation
PUBLIC = {
    '/api/', '/api/swagger.json', '/create_admin', '/favicon.png', '/forgot_password',
    '/login', '/login_keypad', '/login_keypad_code/', '/login_keypad_code/<code>',
    '/login_password', '/logout', '/reset_password',
    '/robots.txt', '/static/<path:filename>', '/swaggerui/<path:filename>',
}

# Not requested by these tests, with the reason
NOT_REQUESTED = {
    '/logout': 'ends the session',
    '/systemctl/<action>': 'reboots or shuts down the computer, restarts services',
    '/video_feed/<unique_id>': 'streams from a camera until the client disconnects',
    '/settings/pi': 'runs system commands as the mycodo user, which needs root',
}

# Pages a default role isn't allowed to open: {route: roles sent elsewhere}
NOT_ALLOWED = {
    '/admin/backup': {'monitor', 'guest', 'kiosk'},
    '/admin/upgrade': {'monitor', 'guest', 'kiosk'},
    '/admin/statistics': {'guest'},
    '/camera': {'guest'},
    '/energy_usage_input_amp': {'guest'},
    '/energy_usage_outputs': {'guest'},
    '/info': {'guest'},
    '/logview': {'guest', 'kiosk'},
    '/settings/action': {'guest', 'kiosk'},
    '/settings/alerts': {'guest', 'kiosk'},
    '/settings/diagnostic': {'guest', 'kiosk'},
    '/settings/function': {'guest', 'kiosk'},
    '/settings/general': {'guest', 'kiosk'},
    '/settings/input': {'guest', 'kiosk'},
    '/settings/measurement': {'guest', 'kiosk'},
    '/settings/output': {'guest', 'kiosk'},
    '/settings/users': {'guest', 'kiosk'},
    '/settings/widget': {'guest', 'kiosk'},
}


@pytest.fixture(autouse=True)
def no_daemon():
    """
    The tests don't run the Mycodo daemon. Routes that ask it for the Output
    states get an empty answer instead of a connection error.
    """
    with mock.patch.object(DaemonControl, 'output_states_all', return_value={}):
        yield


@pytest.fixture(scope='module')
def site():
    """The web app with one user per default role and a few things to show."""
    app = create_app(config=TestConfig)
    with app.app_context():
        populate_db()
        create_admin_user()
        create_guest_user()
        for name, role in (('editor', 'Editor'), ('monitor', 'Monitor'), ('kiosk', 'Kiosk')):
            user = UserFactory()
            user.name = name
            user.email = f'{name}@example.com'
            user.set_password(PASSWORD)
            user.role_id = Role.query.filter_by(name=role).first().id
            user.language = 'en'
            user.save()
        # A custom role that can edit users, but not controllers or settings
        accounts = Role(name='Accounts', edit_users=True, view_settings=True).save()
        user = UserFactory()
        user.name = 'accounts'
        user.email = 'accounts@example.com'
        user.set_password(PASSWORD)
        user.role_id = accounts.id
        user.language = 'en'
        user.save()
        ids = {
            'dashboard_id': Dashboard.query.first().unique_id,
            'method_id': Method(name='Test Method', method_type='Date').save().unique_id,
            'note_id': Notes(name='Test Note', note='note', tags='').save().unique_id,
        }
    return app, ids


def client(app, role=None):
    web = TestApp(app)
    if role:
        with mock.patch('mycodo.mycodo_flask.routes_authentication.login_log'):
            login_user(web, role, PASSWORD)
    return web


def fill(rule, ids):
    """A URL for a route, with sample values for its parameters."""
    values = {'dashboard_id': ids['dashboard_id'], 'method_id': ids['method_id'],
              'unique_id': ids['note_id'], 'filename': 'x.jpg', 'path:filename': 'x.jpg'}
    return re.sub(r'<(?:[a-z]+:)?([a-z_]+)>',
                  lambda m: str(values.get(m.group(1), '1')), rule)


def rules(app, methods=('GET',), with_arguments=True):
    found = set()
    for rule in app.url_map.iter_rules():
        if (set(methods) & rule.methods and (with_arguments or not rule.arguments)
                and not rule.endpoint.endswith('static') and rule.rule not in NOT_REQUESTED):
            found.add(rule.rule)
    return sorted(found)


def test_route_lists_are_current(site):
    """Routes named in this file still exist, so the lists don't go stale."""
    app, _ = site
    existing = {rule.rule for rule in app.url_map.iter_rules()}
    assert not (set(PUBLIC) | set(NOT_REQUESTED) | set(NOT_ALLOWED)) - existing


def test_routes_need_a_login(site):
    """Not logged in, every route except the public ones redirects to the login page or refuses."""
    app, ids = site
    web = client(app)
    opened = []
    for rule in rules(app, methods=('GET', 'POST')):
        if rule in PUBLIC:
            continue
        url = fill(rule, ids)
        method = 'GET' if 'GET' in next(r for r in app.url_map.iter_rules() if r.rule == rule).methods else 'POST'
        headers = {'Accept': 'application/vnd.mycodo.v1+json'} if rule.startswith('/api/') else {}
        try:
            response = web.request(url, method=method, headers=headers, expect_errors=True)
        except Exception as err:  # A view that raised instead of refusing
            opened.append(f'{method} {url}: {type(err).__name__}: {err}')
            continue
        login_redirect = response.status_code in (301, 302) and '/login' in response.headers.get('Location', '')
        if not (login_redirect or response.status_code in (401, 403)):
            opened.append(f'{method} {url}: {response.status_code}')
    assert not opened, "Routes that answer without a login:\n" + "\n".join(opened)


@pytest.mark.parametrize('role', ROLES)
def test_pages_load_for_every_role(site, role):
    """No page fails with a server error for any default role."""
    app, ids = site
    web = client(app, role)
    failed = []
    for rule in rules(app, with_arguments=False) + [
            '/dashboard/<dashboard_id>', '/method-build/<method_id>', '/method-data/<method_id>',
            '/note_edit/<unique_id>', '/admin/dependencies/<device>']:
        if rule in ('/login', '/login_keypad_code/'):
            continue
        url = fill(rule, ids)
        headers = {'Accept': 'application/vnd.mycodo.v1+json'} if rule.startswith('/api/') else {}
        try:
            response = web.get(url, headers=headers, expect_errors=True)
        except Exception as err:  # A view that raised instead of returning
            failed.append(f'{url}: {type(err).__name__}: {err}')
            continue
        if response.status_code >= 500:
            failed.append(f'{url}: {response.status_code}')
    assert not failed, f"Server errors for {role}:\n" + "\n".join(failed)


@pytest.mark.parametrize('url', [
    '/last/not-a-uuid/input/1/0',
    '/export_data/a%22b/1/0/1',
    '/async/1/input/1/0/0',
    '/async_usage/a4d2b1c8-1f3e-4d5a-9b6c-7d8e9f0a1b2c/kWh/not-a-channel/0/0',
])
def test_measurement_routes_only_take_ids(site, url):
    """Values from the URL that go into a measurement query must be a device ID and a channel number."""
    app, _ = site
    assert client(app, 'admin').get(url, expect_errors=True).status_code == 404


def upgrade_page(site, tmp_path, monkeypatch, status='0', releases=('99.0.0',), newer_major=None,
                 force_master=False, branch='8.x'):
    """The upgrade page for an admin, with Mycodo 99.0.0 installed and these releases on GitHub."""
    from mycodo.mycodo_flask import routes_admin
    app, _ = site
    status_file = tmp_path / '.upgrade'
    status_file.write_text(status)
    monkeypatch.setattr(routes_admin, 'UPGRADE_INIT_FILE', str(status_file))
    monkeypatch.setattr(routes_admin, 'FORCE_UPGRADE_MASTER', force_master)
    monkeypatch.setattr(routes_admin, 'UPGRADE_BRANCH', branch)
    release = mock.Mock()
    release.github_upgrade_exists.return_value = (releases[0] != '99.0.0', list(releases), [], releases[0], [])
    release.newer_major_release.return_value = newer_major
    with mock.patch.object(routes_admin, 'internet', return_value=True), \
            mock.patch.object(routes_admin, 'MycodoRelease', return_value=release), \
            mock.patch.object(routes_admin, 'MYCODO_VERSION', '99.0.0'):
        return client(app, 'admin').get('/admin/upgrade').text


def test_upgrade_page_links_to_a_new_major_version(site, tmp_path, monkeypatch):
    """Mycodo 100 is a new install: the page links to it, and offers the newer 99.x release."""
    page = upgrade_page(site, tmp_path, monkeypatch, releases=('99.0.1', '99.0.0'), newer_major='100.0.0')
    assert 'releases/tag/v100.0.0' in page and 'a new install, not an upgrade' in page
    assert 'releases/tag/v99.0.1' in page and 'blob/8.x/CHANGELOG.md' in page
    assert 'If a download fails, nothing is changed' in page
    assert 'Major version change detected' not in page and 'Next Major Version' not in page


def test_upgrade_page_without_an_upgrade(site, tmp_path, monkeypatch):
    page = upgrade_page(site, tmp_path, monkeypatch)
    assert 'running 99.0.0, the newest 99.x release' in page


def test_upgrade_page_after_a_failed_upgrade(site, tmp_path, monkeypatch):
    """It says how to restart the backend and clear the error, from the web interface."""
    page = upgrade_page(site, tmp_path, monkeypatch, status='2')
    assert 'The last upgrade failed' in page
    assert 'Restart Backend' in page and 'Delete File: .upgrade' in page


def test_upgrade_page_for_the_development_version(site, tmp_path, monkeypatch):
    page = upgrade_page(site, tmp_path, monkeypatch, force_master=True)
    assert 'newest unreleased code from the 8.x branch' in page and 'tree/8.x' in page
    assert '/opt/Mycodo/mycodo/config.py' in page


@pytest.mark.parametrize('role', ROLES)
def test_pages_follow_role_permissions(site, role):
    """Roles only see the pages their permissions allow."""
    app, ids = site
    web = client(app, role)
    wrong = []
    for rule, refused_roles in NOT_ALLOWED.items():
        response = web.get(fill(rule, ids), expect_errors=True)
        # Refused pages send the user to the home page (or answer 403)
        location = response.headers.get('Location', '').replace('http://localhost', '')
        refused = response.status_code == 403 or (response.status_code in (301, 302) and location == '/')
        if refused != (role in refused_roles):
            wrong.append(f"{rule}: {'refused' if refused else 'shown'} ({response.status_code})")
    assert not wrong, f"Unexpected for {role}:\n" + "\n".join(wrong)


def csrf_token(web):
    """A form token for the logged-in user, from a page any user can open."""
    page = web.get('/admin/dependencies/0')
    return next(form['csrf_token'].value for form in page.forms.values() if 'csrf_token' in form.fields)


@pytest.mark.parametrize('role', ROLES)
def test_dependency_install_needs_edit_controllers(site, role, tmp_path):
    """Installing runs as root and restarts Mycodo, so only roles that can edit controllers may start it."""
    from mycodo.mycodo_flask import routes_admin
    app, _ = site
    web = client(app, role)
    with mock.patch.object(routes_admin, 'DEPENDENCY_INIT_FILE', str(tmp_path / 'dependency_init')),             mock.patch.object(routes_admin, 'threading') as threading,             mock.patch.object(routes_admin.utils_general, 'return_dependencies', return_value=([], [], [])):
        response = web.post('/admin/dependency_install/MYCODO_RAM', {'csrf_token': csrf_token(web)})

    messages = response.json['data']['messages']
    if role in ('admin', 'editor'):
        threading.Thread.assert_called_once()
        assert messages['success'] == ["Dependency install initiated"]
    else:
        threading.Thread.assert_not_called()
        assert messages['error'] == ["You don't have permission to install dependencies"]
        # The Dependencies page (opened for the form token) writes 0; an install writes 1
        status = tmp_path / 'dependency_init'
        assert not status.exists() or status.read_text() == '0'


def test_dependency_install_only_by_post(site):
    """A GET has no form token, so another site could send it through a logged-in browser."""
    app, _ = site
    response = client(app, 'admin').get('/admin/dependency_install/MYCODO_RAM', expect_errors=True)
    assert response.status_code == 405


@pytest.mark.parametrize('role', ROLES)
def test_reload_wait_page_doesnt_reload(site, role):
    """A link to the wait page (from another site, too) mustn't restart the web interface."""
    from mycodo.mycodo_flask import routes_dashboard
    app, ids = site
    with mock.patch.object(routes_dashboard, 'subprocess') as subprocess:
        response = client(app, role).get(f"/reload_flask/{ids['dashboard_id']}")

    assert response.status_code == 200
    subprocess.Popen.assert_not_called()


def test_first_widget_of_a_type_reloads_the_web_interface(site):
    from mycodo.mycodo_flask import routes_dashboard
    app, ids = site
    web = client(app, 'admin')
    page = web.get(f"/dashboard/{ids['dashboard_id']}")
    token = next(form['csrf_token'].value for form in page.forms.values() if 'csrf_token' in form.fields)
    with mock.patch.object(routes_dashboard.utils_dashboard, 'widget_add', return_value=([], True)),             mock.patch.object(routes_dashboard, 'subprocess') as subprocess:
        response = web.post(f"/dashboard/{ids['dashboard_id']}", {'csrf_token': token, 'widget_add': 'Add'})

    assert response.status_code == 302
    assert response.headers['Location'].endswith(f"/reload_flask/{ids['dashboard_id']}")
    subprocess.Popen.assert_called_once()
    assert 'frontend_reload' in subprocess.Popen.call_args.args[0]


def test_api_needs_a_key(site):
    """API endpoints answer with the admin key, and refuse without a key or with the guest key."""
    import base64
    app, _ = site
    web = client(app)
    api_rules = [rule for rule in rules(app, with_arguments=False)
                 if rule.startswith('/api/') and rule not in PUBLIC]
    assert api_rules
    problems = []
    for rule in api_rules:
        accept = {'Accept': 'application/vnd.mycodo.v1+json'}
        no_key = web.get(rule, headers=accept, expect_errors=True)
        with_key = web.get(rule, headers={**accept, 'X-API-KEY': base64.b64encode(b'secret_admin_api_key')},
                           expect_errors=True)
        if no_key.status_code not in (401, 403):
            problems.append(f'{rule} without a key: {no_key.status_code}')
        if with_key.status_code >= 500 or with_key.status_code in (401, 403):
            problems.append(f'{rule} with the admin key: {with_key.status_code}')
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize('export', ['export_settings', 'export_influxdb'])
@pytest.mark.parametrize('role', ROLES + ('accounts',))
def test_api_exports_need_the_permissions_of_the_export_page(site, role, export):
    """
    The settings archive is the whole settings database, with the SMTP password and every
    user's password hash, so it needs Edit Users as well as Edit Controllers.
    """
    from mycodo.mycodo_flask.api import export_import
    app, _ = site
    web = client(app, role)
    with mock.patch.object(export_import, export, return_value='archive') as make_archive:
        response = web.get(f'/api/export_import/{export}',
                           headers={'Accept': 'application/vnd.mycodo.v1+json'}, expect_errors=True)

    if role == 'admin' or (role == 'editor' and export == 'export_influxdb'):
        assert response.status_code == 200
        make_archive.assert_called_once()
    else:
        assert response.status_code == 403
        make_archive.assert_not_called()


def page_token(web, ids):
    """A form token from the dashboard, which every role can open."""
    page = web.get(f"/dashboard/{ids['dashboard_id']}")
    return next(form['csrf_token'].value for form in page.forms.values() if 'csrf_token' in form.fields)


@pytest.mark.parametrize('url', ['/systemctl/daemon_restart', '/systemctl/shutdown', '/dashboard-add',
                                 '/method-delete/<method_id>'])
def test_actions_refuse_a_get(site, url):
    """A link (from another site, too) can't restart, shut down, add or delete: they take a form with its token."""
    from mycodo.mycodo_flask import routes_general
    app, ids = site
    with mock.patch.object(routes_general, 'subprocess') as subprocess:
        response = client(app, 'admin').get(fill(url, ids), expect_errors=True)
    assert response.status_code == 405
    subprocess.Popen.assert_not_called()


def test_method_build_creates_only_from_the_form(site):
    from mycodo.mycodo_flask import routes_method
    app, ids = site
    web = client(app, 'admin')
    token = page_token(web, ids)
    # The test system lacks the methods' dependencies, so the creation itself is mocked
    with mock.patch.object(routes_method.utils_method, 'method_create', return_value=['missing']) as create:
        web.get('/method-build/0')
        create.assert_not_called()
        web.post('/method-build/0', {'csrf_token': token, 'method_type': 'Date', 'name': 'From the form'})
        create.assert_called_once()


@pytest.mark.parametrize('role, allowed', [('admin', True), ('monitor', False)])
def test_system_commands_by_form(site, role, allowed):
    from mycodo.mycodo_flask import routes_general
    app, ids = site
    web = client(app, role)
    token = page_token(web, ids)
    with mock.patch.object(routes_general, 'subprocess') as subprocess:
        web.post('/systemctl/daemon_restart', {'csrf_token': token})
    if allowed:
        subprocess.Popen.assert_called_once()
        assert 'mycodo_wrapper daemon_restart' in subprocess.Popen.call_args.args[0]
    else:
        subprocess.Popen.assert_not_called()


@pytest.mark.parametrize('role, allowed', [('admin', True), ('monitor', False)])
def test_dashboard_add_by_form(site, role, allowed):
    app, ids = site
    web = client(app, role)
    token = page_token(web, ids)
    with app.app_context():
        before = Dashboard.query.count()
    web.post('/dashboard-add', {'csrf_token': token})
    with app.app_context():
        assert Dashboard.query.count() == before + (1 if allowed else 0)


@pytest.mark.parametrize('role, allowed', [('admin', True), ('monitor', False)])
def test_method_delete_by_form(site, role, allowed):
    app, ids = site
    with app.app_context():
        method_id = Method(name='To delete', method_type='Date').save().unique_id
        # Listed in the method order, as a method created from its form is
        order = DisplayOrder.query.first()
        order.method = ','.join(filter(None, [order.method, method_id]))
        order.save()
    web = client(app, role)
    web.post(f'/method-delete/{method_id}', {'csrf_token': page_token(web, ids)})
    with app.app_context():
        assert Method.query.filter(Method.unique_id == method_id).count() == (0 if allowed else 1)


def test_custom_css_is_served_as_css(site):
    """With Force HTTPS (nosniff), browsers only apply a stylesheet sent as text/css."""
    app, _ = site
    web = client(app, 'admin')
    response = web.get('/custom.css')
    assert response.content_type == 'text/css'


def test_logo_without_an_image_is_not_found(site):
    app, _ = site
    web = client(app, 'admin')
    assert web.get('/logo.jpg', expect_errors=True).status_code == 404


def test_output_states_when_the_daemon_is_stopped(site):
    """The Output page and the API say the daemon isn't running instead of failing."""
    import base64
    import Pyro5.errors
    app, _ = site
    web = client(app, 'admin')
    with mock.patch.object(DaemonControl, 'output_states_all',
                           side_effect=Pyro5.errors.CommunicationError('connection refused')):
        page = web.get('/outputstate', expect_errors=True)
        api = web.get('/api/outputs/', expect_errors=True, headers={
            'Accept': 'application/vnd.mycodo.v1+json',
            'X-API-KEY': base64.b64encode(b'secret_admin_api_key')})
    assert page.status_code == 503 and page.json == {'error': 'The Mycodo daemon is not running'}
    assert api.status_code == 503 and api.json['message'] == 'The Mycodo daemon is not running'



def test_dashboard_generates_missing_widget_html(site):
    """
    Where the widget HTML files were never generated (the Docker image), the
    dashboard showed its widgets empty; it now generates them first (#1543).
    """
    from mycodo.databases.models import Widget
    from mycodo.mycodo_flask import routes_dashboard
    app, ids = site
    with app.app_context():
        widget_id = Widget(dashboard_id=ids['dashboard_id'], graph_type='widget_measurement',
                           name='Test', custom_options='{}').save().unique_id
    try:
        web = client(app, 'admin')
        for missing, calls in ((True, 1), (False, 0)):
            with mock.patch.object(routes_dashboard, 'widget_html_missing', return_value=missing), \
                    mock.patch.object(routes_dashboard, 'generate_widget_html', return_value=[]) as generate:
                assert web.get(f"/dashboard/{ids['dashboard_id']}").status_code == 200
            assert generate.call_count == calls
    finally:
        with app.app_context():
            Widget.query.filter(Widget.unique_id == widget_id).first().delete()


def test_widget_html_missing(tmp_path, monkeypatch):
    from mycodo.mycodo_flask import routes_dashboard
    monkeypatch.setattr(routes_dashboard, 'PATH_TEMPLATE_USER', str(tmp_path))
    assert routes_dashboard.widget_html_missing(['widget_measurement'])
    for part in ('body', 'js', 'js_ready'):
        (tmp_path / f'widget_template_widget_measurement_{part}.html').write_text('')
    assert not routes_dashboard.widget_html_missing(['widget_measurement'])
    assert not routes_dashboard.widget_html_missing([])


@pytest.mark.parametrize('role', ROLES)
def test_log_downloads_need_view_logs(site, tmp_path, role):
    from mycodo.mycodo_flask import routes_general
    app, _ = site
    (tmp_path / 'mycodo.log').write_text('log contents')
    with mock.patch.object(routes_general, 'LOG_PATH', str(tmp_path)):
        response = client(app, role).get('/dl/log/mycodo.log', expect_errors=True)

    if role in ('admin', 'editor', 'monitor'):
        assert response.text == 'log contents'
    else:
        assert response.status_code == 403


# What reads or replaces every user account: (page, button, what the button runs)
ALL_USERS = [
    ('/export', 'export_settings_zip', 'mycodo.mycodo_flask.routes_page.utils_export.export_settings'),
    ('/export', 'settings_import_upload', 'mycodo.mycodo_flask.routes_page.utils_export.import_settings'),
    ('/admin/backup', 'download', 'mycodo.mycodo_flask.routes_admin.send_file'),
    ('/admin/backup', 'restore', 'mycodo.mycodo_flask.routes_admin.subprocess.Popen'),
    ('/settings/diagnostic', 'delete_settings_database',
     'mycodo.mycodo_flask.routes_settings.utils_settings.settings_diagnostic_delete_settings_database'),
]


@pytest.mark.parametrize('role', ROLES + ('accounts',))
@pytest.mark.parametrize('url, button, runs', ALL_USERS)
def test_only_who_edits_users_reaches_all_of_them(site, tmp_path, role, url, button, runs):
    """
    The Editor role can't edit users, so it can't read them all or put others in their place
    with a settings import, a backup, or a new first admin.
    """
    app, ids = site
    backup = tmp_path / 'Mycodo-backup-2026-01-01_00-00-00-8.20.3'
    backup.mkdir()
    (backup / 'mycodo.db').write_text('database')
    web = client(app, role)
    with mock.patch('mycodo.mycodo_flask.routes_admin.BACKUP_PATH', str(tmp_path)), \
            mock.patch(runs, return_value='done') as run:
        response = web.post(url, {'csrf_token': page_token(web, ids), button: 'Go',
                                  'selected_dir': backup.name[len('Mycodo-backup-'):],
                                  'full_path': str(backup)})
        page = web.get(url).maybe_follow().text

    assert response.status_code in (200, 302)
    if role == 'admin':
        run.assert_called_once()
        assert f'name="{button}"' in page
    else:
        run.assert_not_called()
        # The Diagnostics page shows its buttons to every role that can open it
        if (role, url) != ('accounts', '/settings/diagnostic'):
            assert f'name="{button}"' not in page


def test_an_editor_still_exports_measurements_and_makes_backups(site, tmp_path):
    app, ids = site
    web = client(app, 'editor')
    token = page_token(web, ids)
    with mock.patch('mycodo.mycodo_flask.routes_page.utils_export.export_influxdb', return_value='archive') as export:
        web.post('/export', {'csrf_token': token, 'export_influxdb_zip': 'Go'})
    with mock.patch('mycodo.mycodo_flask.routes_admin.BACKUP_PATH', str(tmp_path)), \
            mock.patch('mycodo.mycodo_flask.routes_admin.can_perform_backup', return_value=(1, 10 ** 9, 10 ** 9)), \
            mock.patch('mycodo.mycodo_flask.routes_admin.subprocess.Popen') as popen:
        web.post('/admin/backup', {'csrf_token': token, 'backup': 'Go'})

    export.assert_called_once()
    assert 'backup-create' in popen.call_args.args[0]


@pytest.mark.parametrize('role', ROLES)
def test_camera_streams_need_view_camera(site, role):
    from mycodo.mycodo_flask import routes_general
    app, _ = site
    with mock.patch.object(routes_general, 'Camera') as camera, \
            mock.patch.object(routes_general, 'import_module'), \
            mock.patch.object(routes_general, 'gen', return_value=[b'frame']):
        camera.query.filter.return_value.first.return_value.library = 'test'
        response = client(app, role).get('/video_feed/1', expect_errors=True)

    if role == 'guest':
        assert response.status_code == 403
    else:
        assert response.body == b'frame'


@pytest.mark.parametrize('missing', [None, 'view_logs', 'edit_controllers'])
def test_api_log_tail_needs_both_permissions(site, missing):
    from mycodo.mycodo_flask.api import logs
    app, _ = site
    with mock.patch.object(logs, 'tail_lines', return_value='log contents'), \
            mock.patch.object(logs.utils_general, 'user_has_permission',
                              side_effect=lambda permission, silent=False: permission != missing):
        response = client(app, 'admin').get('/api/log/tail/daemon/3', expect_errors=True,
                                            headers={'Accept': 'application/vnd.mycodo.v1+json'})

    assert response.status_code == (403 if missing else 200)


SMTP_FIELDS = {'form-name': 'EmailAlert', 'smtp_host': 'mail.example.com', 'smtp_protocol': 'ssl',
               'smtp_user': 'user', 'smtp_from_email': 'mycodo@example.com', 'smtp_hourly_max': '5',
               'send_test_to_email': 'someone@example.com'}


@pytest.mark.parametrize('role, changes', [('admin', True), ('editor', False), ('monitor', False)])
@pytest.mark.parametrize('button', [{'save': 'Save'}, {}])
def test_the_mail_server_needs_edit_users(site, role, changes, button):
    """Password reset codes are sent through it. A request without a button saves, too."""
    app, ids = site
    with app.app_context():
        smtp = SMTP.query.first()
        smtp.host = 'before.example.com'
        smtp.save()
    web = client(app, role)
    web.post('/settings/alerts', {'csrf_token': page_token(web, ids), **SMTP_FIELDS, **button})

    with app.app_context():
        assert SMTP.query.first().host == ('mail.example.com' if changes else 'before.example.com')
    assert ('name="save"' in web.get('/settings/alerts').text) == changes


def test_an_editor_can_still_send_a_test_email(site):
    app, ids = site
    web = client(app, 'editor')
    with mock.patch('mycodo.mycodo_flask.utils.utils_settings.send_email') as send_email:
        web.post('/settings/alerts', {'csrf_token': page_token(web, ids), **SMTP_FIELDS, 'send_test': 'Send'})

    send_email.assert_called_once()
    assert send_email.call_args.args[6] == 'someone@example.com'


@pytest.mark.parametrize('sent', [{}, {'custom_layout': 'changed'}])
def test_an_editor_saves_general_settings_but_not_the_layout(site, sent):
    app, _ = site
    with app.app_context():
        misc = Misc.query.first()
        misc.custom_layout = 'saved layout'
        misc.custom_css = ''
        misc.save()
    web = client(app, 'editor')
    page = web.get('/settings/general')
    form = next(f for f in page.forms.values() if f.action == '/settings/general')
    fields = {name: value for name, value in form.submit_fields() if name}
    assert 'custom_layout' not in fields

    settings = 'mycodo.mycodo_flask.utils.utils_settings.'
    with mock.patch(settings + 'update_layout') as update_layout, mock.patch(settings + 'DaemonControl'), \
            mock.patch(settings + 'subprocess'):
        web.post('/settings/general', {**fields, 'custom_css': 'a {}', **sent})

    update_layout.assert_not_called()
    with app.app_context():
        misc = Misc.query.first()
        assert (misc.custom_layout, misc.custom_css) == ('saved layout', 'a {}')
        misc.custom_layout = misc.custom_css = ''
        misc.save()
