# coding=utf-8
"""
Passwords and API keys in module options ('secret' options) are never sent to the web
interface's pages or the API, and an empty field keeps the saved value.
"""
import base64
import json
from types import SimpleNamespace

import mock
import pytest
from webtest import TestApp
from werkzeug.datastructures import MultiDict

from mycodo.config import TestConfig
from mycodo.databases.models import (Actions, Input, Output, OutputChannel, Role,
                                     populate_db)
from mycodo.mycodo_client import DaemonControl
from mycodo.mycodo_flask.app import create_app
from mycodo.mycodo_flask.utils import utils_general
from mycodo.tests.software_tests.conftest import (create_admin_user,
                                                  create_guest_user,
                                                  login_user)
from mycodo.tests.software_tests.factories import UserFactory
from mycodo.utils.actions import parse_action_information
from mycodo.utils.inputs import parse_input_information
from mycodo.utils.outputs import parse_output_information

PASSWORD = '53CR3t_p4zZW0rD'
ROLES = ('admin', 'monitor', 'guest', 'kiosk')

# Built-in options that hold a password or an API key: (module type, unique name, option, level)
CREDENTIALS = [
    ('input', 'MQTT_PAHO', 'mqtt_password', 'custom_options'),
    ('input', 'MQTT_PAHO_JSON', 'mqtt_password', 'custom_options'),
    ('input', 'TTN_DATA_STORAGE', 'app_api_key', 'custom_options'),
    ('input', 'TTN_DATA_STORAGE_TTN_V3', 'app_api_key', 'custom_options'),
    ('input', 'TTN_DATA_STORAGE_TTN_V3_JMESPATH', 'app_api_key', 'custom_options'),
    ('input', 'OPENWEATHERMAP_CALL_ONECALL', 'api_key', 'custom_options'),
    ('input', 'OPENWEATHERMAP_CALL_WEATHER', 'api_key', 'custom_options'),
    ('output', 'MQTT_PAHO', 'password', 'custom_channel_options'),
    ('output', 'MQTT_PAHO_PWM', 'password', 'custom_channel_options'),
    ('output', 'MQTT_PAHO_VALUE', 'password', 'custom_channel_options'),
    ('output', 'remote_output', 'api_key', 'custom_options'),
    ('output', 'remote_output_pwm', 'api_key', 'custom_options'),
    ('action', 'mqtt_publish', 'password', 'custom_options'),
    ('action', 'mqtt_publish_input', 'password', 'custom_options'),
]

SECRETS = ('SECRET-input', 'SECRET-action', 'SECRET-channel', 'SECRET-remote')


def option(modules, name, option_id, level):
    return next(o for o in modules[name][level] if o.get('id') == option_id)


def test_credential_options_are_secret():
    modules = {'input': parse_input_information(), 'output': parse_output_information(),
               'action': parse_action_information()}
    missing = [f'{kind} {name} {option_id}' for kind, name, option_id, level in CREDENTIALS
               if name not in modules[kind] or not option(modules[kind], name, option_id, level).get('secret')]
    assert not missing, "Not marked secret:\n" + "\n".join(missing)


def test_redact_secret_options():
    with mock.patch.object(utils_general, 'secret_option_ids', return_value=frozenset({'mqtt_password'})):
        redacted = json.loads(utils_general.redact_secret_options(
            json.dumps({'mqtt_password': 'hunter2', 'mqtt_hostname': 'broker.local'})))
        assert redacted == {'mqtt_password': '', 'mqtt_hostname': 'broker.local'}
        assert utils_general.redact_secret_options('') == ''
        assert utils_general.redact_secret_options(None) is None


#
# Saving: an empty field keeps the saved value
#

OPTIONS = {'MODULE': {
    'custom_options': [
        {'id': 'pw', 'type': 'text', 'secret': True, 'name': 'Password'},
        {'id': 'user', 'type': 'text', 'name': 'User'},
    ],
    'custom_channel_options': [
        {'id': 'pw', 'type': 'text', 'secret': True, 'name': 'Password'},
    ],
}}


def save(form, saved):
    device = SimpleNamespace(device='MODULE', custom_options=json.dumps(saved))
    error, options = utils_general.custom_options_return_json([], OPTIONS, MultiDict(form), mod_dev=device)
    assert not error
    return json.loads(options)


def test_empty_secret_keeps_the_saved_value():
    assert save({'pw': '', 'user': 'bob'}, {'pw': 'hunter2', 'user': 'alice'}) == {'pw': 'hunter2', 'user': 'bob'}


def test_secret_can_be_changed():
    assert save({'pw': 'n3w', 'user': ''}, {'pw': 'hunter2', 'user': 'alice'}) == {'pw': 'n3w', 'user': ''}


def test_empty_secret_without_a_saved_value():
    assert save({'pw': '', 'user': 'bob'}, {}) == {'pw': '', 'user': 'bob'}


@pytest.mark.parametrize('submitted, expected', [('', 'hunter2'), ('n3w', 'n3w')])
def test_channel_secret(submitted, expected):
    error, options = utils_general.custom_channel_options_return_json(
        [], OPTIONS, MultiDict({'dev_0_pw': submitted}), 'dev', 0, device='MODULE',
        saved_options=json.dumps({'pw': 'hunter2'}))
    assert not error
    assert json.loads(options)['pw'] == expected


#
# Pages and API, with a module of each kind that has a secret
#

@pytest.fixture(autouse=True)
def no_daemon():
    with mock.patch.object(DaemonControl, 'output_states_all', return_value={}):
        yield


@pytest.fixture(scope='module')
def site():
    app = create_app(config=TestConfig)
    with app.app_context():
        populate_db()
        create_admin_user()
        create_guest_user()
        for name, role in (('monitor', 'Monitor'), ('kiosk', 'Kiosk')):
            user = UserFactory()
            user.name = name
            user.email = f'{name}@example.com'
            user.set_password(PASSWORD)
            user.role_id = Role.query.filter_by(name=role).first().id
            user.language = 'en'
            user.save()

        mqtt_input = Input(name='MQTT', device='MQTT_PAHO', interface='Mycodo',
                           custom_options=json.dumps({'mqtt_hostname': 'broker.local',
                                                      'mqtt_password': 'SECRET-input'})).save()
        action = Actions(function_id=mqtt_input.unique_id, function_type='input',
                         action_type='mqtt_publish_input',
                         custom_options=json.dumps({'password': 'SECRET-action'})).save()
        # i2c_bus as Output adds set it (the column's default, '', can't be dumped as an integer)
        mqtt_output = Output(name='MQTT Output', output_type='MQTT_PAHO', i2c_bus=1, custom_options='{}').save()
        OutputChannel(output_id=mqtt_output.unique_id, channel=0, name='',
                      custom_options=json.dumps({'password': 'SECRET-channel'})).save()
        remote = Output(name='Remote', output_type='remote_output', i2c_bus=1,
                        custom_options=json.dumps({'api_key': 'SECRET-remote'})).save()
        OutputChannel(output_id=remote.unique_id, channel=0, name='', custom_options='{}').save()
        ids = {'input': mqtt_input.unique_id, 'action': action.unique_id}
    utils_general.secret_option_ids.cache_clear()
    return app, ids


def client(app, role):
    web = TestApp(app)
    with mock.patch('mycodo.mycodo_flask.routes_authentication.login_log'):
        login_user(web, role, PASSWORD)
    return web


@pytest.mark.parametrize('role', ROLES)
def test_pages_never_contain_secrets(site, role):
    app, ids = site
    web = client(app, role)
    found = []
    for url in ['/input', f"/input?input_type=options&input_id={ids['input']}",
                f"/input?input_type=actions&input_id={ids['input']}&action_id={ids['action']}",
                '/output']:
        response = web.get(url, expect_errors=True)
        assert response.status_code < 500, f'{url}: {response.status_code}'
        found += [f'{url}: {secret}' for secret in SECRETS if secret in response.text]
    assert not found, "Secrets in pages:\n" + "\n".join(found)


def test_input_options_page_marks_a_saved_secret(site):
    app, ids = site
    page = client(app, 'admin').get(f"/input?input_type=options&input_id={ids['input']}").text
    assert 'type="password"' in page
    assert 'Saved (leave empty to keep it)' in page
    assert 'broker.local' in page  # Other options still show their values


@pytest.mark.parametrize('url', ['/api/settings/inputs', '/api/settings/outputs', '/api/outputs/'])
def test_api_never_returns_secrets(site, url):
    app, _ = site
    web = TestApp(app)
    response = web.get(url, headers={'Accept': 'application/vnd.mycodo.v1+json',
                                     'X-API-KEY': base64.b64encode(b'secret_admin_api_key')})
    assert response.status_code == 200
    assert not [secret for secret in SECRETS if secret in response.text]
    if url == '/api/settings/inputs':
        assert 'broker.local' in response.text
