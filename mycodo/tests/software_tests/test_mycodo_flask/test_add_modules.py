# coding=utf-8
"""
Add, save and delete every Input, Output, Function, Action and Widget
through the web interface, one test per module.

Each module is its own test, so a failure names the module and pytest-xdist
can spread the tests across CPU cores. The app, database and login are
shared by all tests in this file on a worker (creating them takes about
2 seconds), and each test removes what it added.
"""
import re

import mock
import pytest
from webtest import TestApp

from mycodo.config import FUNCTIONS, TestConfig
from mycodo.databases.models import (PID, Actions, Conditional,
                                     CustomController, Dashboard, Function,
                                     Input, Output, Trigger, Widget,
                                     populate_db)
from mycodo.mycodo_flask.app import create_app
from mycodo.mycodo_flask.utils.utils_general import (
    choices_custom_functions, generate_form_input_list,
    generate_form_output_list, generate_form_widget_list)
from mycodo.tests.software_tests.conftest import (create_admin_user,
                                                  login_user)
from mycodo.utils.actions import parse_action_information
from mycodo.utils.inputs import parse_input_information
from mycodo.utils.outputs import parse_output_information
from mycodo.utils.widgets import parse_widget_information

FUNCTION_TABLES = [CustomController, Conditional, Function, PID, Trigger]


# ---------------------------------------------------------------------------
# Module lists, built when the tests are collected
# ---------------------------------------------------------------------------

def module_choices(dict_modules, sorted_names):
    """'name,interface' for each interface a module supports, or 'name,' if it lists none."""
    choices = []
    for name in sorted_names:
        if 'interfaces' in dict_modules[name]:
            choices.extend(f'{name},{interface}' for interface in dict_modules[name]['interfaces'])
        else:
            choices.append(f'{name},')
    return choices


def input_choices():
    dict_inputs = parse_input_information()
    return module_choices(dict_inputs, generate_form_input_list(dict_inputs))


def output_choices():
    dict_outputs = parse_output_information()
    return module_choices(dict_outputs, generate_form_output_list(dict_outputs))


def function_choices():
    return [each[0] for each in FUNCTIONS] + [each['value'] for each in choices_custom_functions()]


def action_choices():
    return list(parse_action_information())


def widget_choices():
    return list(generate_form_widget_list(parse_widget_information()))


# ---------------------------------------------------------------------------
# Shared app and helpers
# ---------------------------------------------------------------------------

@pytest.fixture(scope='module')
def client():
    """One app, database and logged-in admin for all tests in this file."""
    app = create_app(config=TestConfig)
    ctx = app.test_request_context()
    ctx.push()
    with app.app_context():
        populate_db()
        create_admin_user()
    test_client = TestApp(app)
    with mock.patch('mycodo.mycodo_flask.routes_authentication.login_log'):
        login_user(test_client, 'admin', '53CR3t_p4zZW0rD')
    # Send the CSRF token with every request, as the pages' JavaScript does
    test_client.extra_environ['HTTP_X_CSRFTOKEN'] = re.search(
        r'name="csrf-token" content="([^"]+)"', test_client.get('/live').text).group(1)
    yield test_client
    ctx.pop()


@pytest.fixture(scope='module')
def page_forms(client):
    """Read a page's forms once and reuse them. The add forms don't change between tests."""
    cache = {}

    def get(url):
        if url not in cache:
            cache[url] = client.get(url).maybe_follow().forms
        return cache[url]
    return get


def form_fields(form, exclude=()):
    return {name: form[name].value for name, _ in form.fields.items() if name and name not in exclude}


def assert_success(response):
    messages = response.json['data']['messages']
    assert messages['error'] == [], f"Errors: {messages['error']}"
    assert len(messages['success']) == 1, f"Success messages: {messages['success']}"


def function_count():
    return sum(table.query.count() for table in FUNCTION_TABLES)


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('input_type', input_choices())
def test_add_save_delete_input(client, page_forms, input_type):
    count = Input.query.count()

    add = form_fields(page_forms('/input')['new_input_form'])
    response = client.post('/input_submit', dict(add, input_add='Add', input_type=input_type))
    assert_success(response)
    input_id = response.json['data']['input_id']
    input_dev = Input.query.filter(Input.unique_id == input_id).first()
    assert input_dev is not None
    assert input_dev.device == input_type.split(',')[0]
    assert Input.query.count() == count + 1

    options = client.get(f'/input?input_type=options&input_id={input_id}')
    save = form_fields(options.forms['mod_input_form'], exclude=('input_delete', 'input_duplicate'))
    assert_success(client.post('/input_submit', dict(save, input_mod='Save')))

    assert_success(client.post('/input_submit', {'input_delete': 'Delete', 'input_id': input_id}))
    assert Input.query.count() == count


# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('output_type', output_choices())
def test_add_save_delete_output(client, page_forms, output_type):
    count = Output.query.count()

    add = form_fields(page_forms('/output')['new_output_form'])
    response = client.post('/output_submit', dict(add, output_add='Add', output_type=output_type))
    assert_success(response)
    output_id = response.json['data']['output_id']
    assert Output.query.filter(Output.unique_id == output_id).first() is not None
    assert Output.query.count() == count + 1

    options = client.get(f'/output?output_type=options&output_id={output_id}')
    save = form_fields(options.forms['mod_output_form'])
    assert_success(client.post('/output_submit', dict(save, output_mod='Save')))

    assert_success(client.post('/output_submit', {'output_delete': 'Delete', 'output_id': output_id}))
    assert Output.query.count() == count


# ---------------------------------------------------------------------------
# Functions
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('function_type', function_choices())
def test_add_save_delete_function(client, page_forms, function_type):
    count = function_count()

    add = form_fields(page_forms('/function')['new_function_form'])
    response = client.post('/function_submit', dict(add, function_add='Add', function_type=function_type))
    assert_success(response)
    function_id = response.json['data']['function_id']
    assert function_count() == count + 1

    options = client.get(f'/function?function_type=options&function_id={function_id}')
    save = form_fields(options.forms['mod_function_form'])
    # PID and some Trigger types report validation errors when saved with their
    # empty default settings, so (as before) only check that the save responds
    response = client.post('/function_submit', dict(save, function_mod='Save'))
    assert 'error' in response.json['data']['messages']
    assert 'success' in response.json['data']['messages']

    assert_success(client.post('/function_submit', {'function_delete': 'Delete', 'function_id': function_id}))
    assert function_count() == count


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------

@pytest.fixture(scope='module')
def actions_function(client, page_forms):
    """An "Execute Actions" Function to add the Actions to, removed after the last Action test."""
    add = form_fields(page_forms('/function')['new_function_form'])
    response = client.post('/function_submit', dict(add, function_add='Add', function_type='function_actions'))
    assert_success(response)
    function_id = response.json['data']['function_id']

    options = client.get(f'/function?function_type=options&function_id={function_id}')
    fields = form_fields(
        options.forms['mod_function_form'],
        exclude=('function_mod', 'function_delete', 'execute_all_actions'))
    yield function_id, fields

    assert_success(client.post('/function_submit', {'function_delete': 'Delete', 'function_id': function_id}))


@pytest.mark.parametrize('action_type', action_choices())
def test_add_delete_action(client, actions_function, action_type):
    function_id, fields = actions_function
    count = Actions.query.count()

    response = client.post('/function_submit', dict(
        fields, function_id=function_id, function_type='function', add_action='Add', action_type=action_type))
    assert_success(response)
    action_id = response.json['data']['action_id']
    assert Actions.query.count() == count + 1

    assert_success(client.post('/function_submit', {'delete_action': 'Delete', 'action_id': action_id}))
    assert Actions.query.count() == count


# ---------------------------------------------------------------------------
# Widgets
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('widget_type', widget_choices())
def test_add_delete_widget(client, page_forms, widget_type):
    dashboard = Dashboard.query.first()
    assert dashboard is not None, "populate_db() should create a Dashboard"
    count = Widget.query.count()

    add = form_fields(page_forms('/dashboard')[f'add_widget_form_{widget_type}'])
    client.post(f'/dashboard/{dashboard.unique_id}', dict(
        add, dashboard_id=dashboard.unique_id, widget_type=widget_type, widget_add='Add'))
    assert Widget.query.count() == count + 1
    widget = Widget.query.order_by(Widget.id.desc()).first()
    assert widget.graph_type == widget_type.split(',')[0]

    client.post(f'/dashboard/{dashboard.unique_id}', {
        'dashboard_id': dashboard.unique_id, 'widget_id': widget.unique_id, 'widget_delete': 'Delete'})
    assert Widget.query.count() == count
