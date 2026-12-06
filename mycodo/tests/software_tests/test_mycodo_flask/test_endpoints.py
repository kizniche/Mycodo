# coding=utf-8
"""functional tests for flask endpoints."""
import base64
import json
import random
import time

import mock

from mycodo.databases.models import User
from mycodo.tests.software_tests.conftest import login_user
from mycodo.tests.software_tests.factories import UserFactory
from mycodo.utils.utils import random_alphanumeric


# ----------------------
#   Non-Logged In Tests
# ----------------------
def redirects_to_login_page(testapp, endpoint):
    """helper function that verifies that we see the login page."""
    response = testapp.get(endpoint, expect_errors=True).maybe_follow()
    assert response.status_code == 200, "Response Status Failure: {}".format(endpoint)
    assert "Mycodo Login" in response


def redirects_to_admin_creation_page(testapp, endpoint):
    """helper function that verifies that we see the admin creation page."""
    response = testapp.get(endpoint, expect_errors=True).maybe_follow()
    assert response.status_code == 200, "Response Status Failure: {}".format(endpoint)
    assert "<!-- Route: /create_admin -->" in response


def test_sees_admin_creation_form(testapp):
    """No Admin user exists: user sees the admin creation page."""
    print("\nTest: test_sees_admin_creation_form")
    # Delete all admin users to show the admin creation form
    for each_admin in User.query.filter_by(role_id=1).all():
        each_admin.delete()
    expected_body_msg = "<!-- Route: /create_admin -->"
    assert expected_body_msg in testapp.get('/').maybe_follow()


def test_does_not_see_admin_creation_form(testapp):
    """Admin user exists: user sees the normal login page."""
    print("\nTest: test_does_not_see_admin_creation_form")
    expected_body_msg = "<!-- Route: /login_password -->"
    assert expected_body_msg in testapp.get('/').maybe_follow()


def test_routes_when_not_logged_in(testapp):
    """
    Verifies behavior of these endpoints when not logged in.
    All endpoint requests should redirect to the login page.
    """
    print("\nTest: test_routes_when_not_logged_in")
    routes = [
        '',
        'admin/backup',
        'admin/statistics',
        'admin/upgrade',
        'async/0/0/0/0/0',
        'camera',
        'dl/0/0',
        'daemonactive',
        'dashboard',
        'export',
        'function',
        'outputstate',
        'graph-async',
        'info',
        'input',
        'last/0/0/0/0',
        'live',
        'logout',
        'logview',
        'method',
        'method-build/0',
        'method-data/0',
        'method-delete/0',
        'output',
        'remote/setup',
        'settings/alerts',
        'settings/general',
        'settings/input',
        'settings/measurement',
        'settings/users',
        'systemctl/restart',
        'systemctl/shutdown',
        'energy_usage_outputs',
        'energy_usage_input_amp',
        'video_feed/0'
    ]
    for index, route in enumerate(routes):
        print("test_routes_when_not_logged_in: Test Route ({}/{}): testapp.get('/{}').maybe_follow()".format(
            index + 1, len(routes), route))
        redirects_to_login_page(testapp=testapp, endpoint='/{add}'.format(add=route))


# ---------------
#   API Endpoints
# ---------------
api_endpoints = [
    ('choices/controllers', 'choices controllers'),
    ('choices/inputs/measurements', '"choices inputs measurements":'),
    ('choices/outputs/devices', '"choices outputs devices":'),
    ('choices/outputs/measurements', '"choices outputs measurements":'),
    ('choices/pids/measurements', '"choices pids measurements":'),
    ('settings/device_measurements', '"device measurement settings":'),
    ('settings/inputs', '"input settings":'),
    ('settings/measurements', '"measurement settings":'),
    ('settings/outputs', '"output settings":'),
    ('settings/pids', '"pid settings":'),
    ('settings/triggers', '"trigger settings":'),
    ('settings/units', '"unit settings":'),
    ('settings/users', '"user settings":'),
]


@mock.patch('mycodo.mycodo_flask.routes_authentication.login_log')
def test_api_logged_in_as_admin(_, testapp):
    """Verifies behavior of these API endpoints for a logged in admin user."""
    print("\nTest: test_api_logged_in_as_admin")

    print("test_routes_logged_in_as_admin: login_user(testapp, 'admin', '53CR3t_p4zZW0rD')")
    login_user(testapp, 'admin', '53CR3t_p4zZW0rD')

    # Test all endpoints
    for index, route in enumerate(api_endpoints):
        print("test_routes_logged_in_as_admin: Test Route ({}/{}): testapp.get('/api/{}')".format(
            index + 1, len(api_endpoints), route[0]))
        response = testapp.get(
            '/api/{add}'.format(add=route[0]),
            headers={'Accept': 'application/vnd.mycodo.v1+json'})
        assert response.status_code == 200, "Endpoint Tested: {page}".format(page=route[0])
        assert route[1] in response, "Unexpected HTTP Response: \n{body}".format(body=response.body)


@mock.patch('mycodo.mycodo_flask.routes_authentication.login_log')
def test_api_with_admin_apikey_in_header(_, testapp):
    """Verifies behavior of these API endpoints with an apikey in the header."""
    print("\nTest: test_api_with_admin_apikey_in_header")

    # Test all endpoints
    for index, route in enumerate(api_endpoints):
        print("test_api_with_admin_apikey_in_header: Test Route ({}/{}): testapp.get('/api/{}')".format(
            index + 1, len(api_endpoints), route[0]))
        response = testapp.get(
            '/api/{add}'.format(add=route[0]),
            headers={
                'Accept': 'application/vnd.mycodo.v1+json',
                'X-API-KEY': base64.b64encode(b'secret_admin_api_key')
            }
        )
        assert response.status_code == 200, "Endpoint Tested: {page}".format(page=route[0])
        assert route[1] in response, "Unexpected HTTP Response: \n{body}".format(body=response.body)


@mock.patch('mycodo.mycodo_flask.routes_authentication.login_log')
def test_api_measurement_post_get(_, testapp):
    """Verifies behavior of these API endpoints with an apikey in the header to post and get a measurement."""
    print("\nTest: test_api_measurement_post_get")

    from datetime import datetime

    # Add two measurements
    measurements_random = [random.uniform(0.0, 100000.0), random.uniform(0.0, 100000.0)]
    unique_id = random_alphanumeric(12)
    headers = {'Accept': 'application/vnd.mycodo.v1+json',
               'X-API-KEY': base64.b64encode(b'secret_admin_api_key'),
               'Content-Type': 'application/json'}
    for each_measurement in measurements_random:
        data = f'{{"timestamp": "{datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.%fZ")}"}}'
        endpoint = 'measurements/create/{id}/C/0/{val}'.format(id=unique_id, val=each_measurement)
        print("test_api_measurement_post_get: testapp.post('/api/{ep}')".format(ep=endpoint))
        response = testapp.post('/api/{ep}'.format(ep=endpoint), data, headers)
        assert response.status_code == 200, "Endpoint Tested: {page}".format(page=endpoint)
        assert {"message": "Success"} == json.loads(response.text), "Unexpected HTTP Response: \n{body}".format(
            body=response.body)

    # Read last stored measurement
    endpoint = 'measurements/last/{id}/C/0/1000'.format(id=unique_id)
    print("test_api_measurement_post_get: testapp.get('/api/{ep}')".format(ep=endpoint))
    response = testapp.get('/api/{ep}'.format(ep=endpoint), headers=headers)
    assert response.status_code == 200, "Endpoint Tested: {page}".format(page=endpoint)
    assert measurements_random[1] == json.loads(response.text)['value'], "Unexpected HTTP Response: \n{body}".format(
        body=response.body)

    epoch_end = int(time.time()) + 1
    epoch_start = epoch_end - 5
    measurements_sum = 0

    # Read historical stored measurements
    endpoint = 'measurements/historical/{id}/C/0/{start}/{end}'.format(id=unique_id, start=epoch_start, end=epoch_end)
    print("test_api_measurement_post_get: testapp.get('/api/{ep}')".format(ep=endpoint))
    response = testapp.get('/api/{ep}'.format(ep=endpoint), headers=headers)
    assert response.status_code == 200, "Endpoint Tested: {page}".format(page=endpoint)
    measurement_found_first = False
    measurement_found_second = False
    for each_set in json.loads(response.text)['measurements']:
        if each_set['value'] == measurements_random[0]:
            measurement_found_first = True
            measurements_sum += each_set['value']
        if each_set['value'] == measurements_random[1]:
            measurement_found_second = True
            measurements_sum += each_set['value']
    assert measurement_found_first and measurement_found_second, "Unexpected HTTP Response: \n{body}".format(
        body=response.body)

    # Read historical stored measurements (epoch_end = 0)
    endpoint = 'measurements/historical/{id}/C/0/{start}/{end}'.format(id=unique_id, start=epoch_start, end=0)
    print("test_api_measurement_post_get: testapp.get('/api/{ep}')".format(ep=endpoint))
    response = testapp.get('/api/{ep}'.format(ep=endpoint), headers=headers)
    assert response.status_code == 200, "Endpoint Tested: {page}".format(page=endpoint)
    measurement_found_first = False
    measurement_found_second = False
    for each_set in json.loads(response.text)['measurements']:
        if each_set['value'] == measurements_random[0]:
            measurement_found_first = True
        if each_set['value'] == measurements_random[1]:
            measurement_found_second = True
    assert measurement_found_first and measurement_found_second, "Unexpected HTTP Response: \n{body}".format(
        body=response.body)

    # Read past stored measurements
    endpoint = 'measurements/past/{id}/C/0/5'.format(id=unique_id)
    print("test_api_measurement_post_get: testapp.get('/api/{ep}')".format(ep=endpoint))
    response = testapp.get('/api/{ep}'.format(ep=endpoint), headers=headers)
    assert response.status_code == 200, "Endpoint Tested: {page}".format(page=endpoint)
    measurement_found_first = False
    measurement_found_second = False
    for each_set in json.loads(response.text)['measurements']:
        if each_set['value'] == measurements_random[0]:
            measurement_found_first = True
        if each_set['value'] == measurements_random[1]:
            measurement_found_second = True
    assert measurement_found_first and measurement_found_second, "Unexpected HTTP Response: \n{body}".format(
        body=response.body)


@mock.patch('mycodo.mycodo_flask.routes_authentication.login_log')
def test_api_with_guest_apikey_in_header_403_forbidden(_, testapp):
    """Verifies behavior of these API endpoints with an apikey in the header."""
    print("\nTest: test_api_with_guest_apikey_in_header_403_forbidden")

    # Test all endpoints
    for index, route in enumerate(api_endpoints):
        print("test_api_with_guest_apikey_in_header_403_forbidden: Test Route ({}/{}): testapp.get('/api/{}')".format(
            index + 1, len(api_endpoints), route[0]))
        response = testapp.get(
            '/api/{add}'.format(add=route[0]),
            headers={
                'Accept': 'application/vnd.mycodo.v1+json',
                'X-API-KEY': base64.b64encode(b'secret_guest_api_key')
            },
            expect_errors=True
        ).maybe_follow()
        assert response.status_code == 403, "Endpoint Tested: {page}".format(page=route[0])


def test_api_when_not_logged_in(testapp):
    """
    Verifies behavior of these API endpoints when not logged in.
    All API endpoint requests should return 401 (unauthorized).
    """
    print("\nTest: test_api_when_not_logged_in")
    routes = [
        'choices/controllers',
        'choices/inputs/measurements',
        'choices/outputs/devices',
        'choices/outputs/measurements',
        'choices/pids/measurements',
        'settings/device_measurements',
        'settings/inputs',
        'settings/measurements',
        'settings/outputs',
        'settings/pids',
        'settings/triggers',
        'settings/units',
        'settings/users'
    ]
    for index, route in enumerate(routes):
        print("test_api_when_not_logged_in: Test Route ({}/{}): testapp.get('/api/{}').maybe_follow()".format(
            index + 1, len(routes), route))
        response = testapp.get(
            '/api/{add}'.format(add=route),
            headers={'Accept': 'application/vnd.mycodo.v1+json'},
            expect_errors=True).maybe_follow()
        assert response.status_code == 401, "Response Status Failure: {}".format('/api/{add}'.format(add=route))


def test_api_docs_when_not_logged_in(testapp):
    """
    Verifies behavior of these API endpoints when not logged in.
    API docs endpoint endpoint requests should return 200.
    """
    response = testapp.get('/api').maybe_follow()
    assert response.status_code == 200, "Endpoint Tested: /api"
    assert 'Mycodo API' in response, "Unexpected HTTP Response: \n{body}".format(body=response.body)


# ---------------------------
#   Tests Logged in as Admin
# ---------------------------
@mock.patch('mycodo.mycodo_flask.routes_authentication.login_log')
def test_routes_logged_in_as_admin(_, testapp):
    """Verifies behavior of these endpoints for a logged in admin user."""
    print("\nTest: test_routes_logged_in_as_admin")

    print("test_routes_logged_in_as_admin: login_user(testapp, 'admin', '53CR3t_p4zZW0rD')")
    login_user(testapp, 'admin', '53CR3t_p4zZW0rD')

    # Test if the navigation bar is seen on the main page
    sees_navbar(testapp)

    # Test all endpoints
    routes = [
        ('api', 'Mycodo API'),
        ('admin/backup', '<!-- Route: /admin/backup -->'),
        ('admin/statistics', '<!-- Route: /admin/statistics -->'),
        ('admin/upgrade', '<!-- Route: /admin/upgrade -->'),
        ('settings/alerts', '<!-- Route: /settings/alerts -->'),
        ('settings/general', '<!-- Route: /settings/general -->'),
        ('settings/input', '<!-- Route: /settings/input -->'),
        ('settings/measurement', '<!-- Route: /settings/measurement -->'),
        ('settings/users', '<!-- Route: /settings/users -->'),
        ('camera', '<!-- Route: /camera -->'),
        ('dashboard', '<!-- Route: /dashboard -->'),
        ('input', '<!-- Route: /input -->'),
        ('export', '<!-- Route: /export -->'),
        ('forgot_password', '<!-- Route: /forgot_password -->'),
        ('function', '<!-- Route: /function -->'),
        ('graph-async', '<!-- Route: /graph-async -->'),
        ('info', '<!-- Route: /info -->'),
        ('live', '<!-- Route: /live -->'),
        ('logview', '<!-- Route: /logview -->'),
        ('method', '<!-- Route: /method -->'),
        ('method-build/-1', 'admin logged in'),
        ('notes', '<!-- Route: /notes -->'),
        ('note_edit/0', 'admin logged in'),
        ('output', '<!-- Route: /output -->'),
        ('remote/setup', '<!-- Route: /remote/setup -->'),
        ('reset_password', '<!-- Route: /reset_password -->'),
        ('energy_usage_outputs', '<!-- Route: /energy_usage_outputs -->'),
        ('energy_usage_input_amp', '<!-- Route: /energy_usage_input_amp -->')
    ]

    for index, route in enumerate(routes):
        print("test_routes_logged_in_as_admin: Test Route ({}/{}): testapp.get('/{}').maybe_follow()".format(
            index + 1, len(routes), route[0]))
        response = testapp.get('/{add}'.format(add=route[0])).maybe_follow()
        assert response.status_code == 200, "Endpoint Tested: {page}".format(page=route[0])
        assert route[1] in response, "Unexpected HTTP Response: \n{body}".format(body=response.body)


# ---------------------------
#   Tests Logged in as Guest
# ---------------------------
@mock.patch('mycodo.mycodo_flask.routes_authentication.login_log')
def test_routes_logged_in_as_guest(_, testapp):
    """Verifies behavior of these endpoints for a logged in guest user."""
    print("\nTest: test_routes_logged_in_as_guest")

    print("test_routes_logged_in_as_guest: login_user(testapp, 'guest', '53CR3t_p4zZW0rD')")
    login_user(testapp, 'guest', '53CR3t_p4zZW0rD')

    # Test if the navigation bar is seen on the main page
    sees_navbar(testapp)

    # Test all endpoints
    routes = [
        ('admin/backup', '<!-- Route: /live -->'),
        ('admin/upgrade', '<!-- Route: /live -->'),
        ('admin/statistics', '<!-- Route: /live -->'),
        ('remote/setup', '<!-- Route: /live -->'),
        ('settings/alerts', '<!-- Route: /live -->'),
        ('settings/diagnostic', '<!-- Route: /live -->'),
        ('settings/general', '<!-- Route: /live -->'),
        ('settings/measurement', '<!-- Route: /live -->'),
        ('settings/users', '<!-- Route: /live -->'),
        ('systemctl/restart', '<!-- Route: /live -->'),
        ('systemctl/shutdown', '<!-- Route: /live -->')
    ]
    for index, route in enumerate(routes):
        print("test_routes_logged_in_as_guest: Test Route ({}/{}): testapp.get('/{}').maybe_follow()".format(
            index + 1, len(routes), route[0]))
        response = testapp.get('/{add}'.format(add=route[0])).maybe_follow()
        assert response.status_code == 200, "Endpoint Tested: {page}".format(page=route[0])
        assert route[1] in response, "Unexpected HTTP Response: \n{body}".format(body=response.body)


def create_user(mycodo_db, role_id, name, password):
    """Create fake admin user."""
    new_user = UserFactory()
    new_user.name = name
    new_user.set_password(password)
    new_user.role_id = role_id
    mycodo_db.add(new_user)
    mycodo_db.commit()
    return new_user


def sees_navbar(testapp):
    """Test if the navbar is seen at the endpoint '/'"""
    # Test if the navigation bar is seen on the main page
    print("sees_navbar(testapp): {}".format(testapp))
    response = testapp.get('/').maybe_follow()
    assert response.status_code == 200
    navbar_strings = [
        'Asynchronous Graphs',
        'Camera',
        'Configure',
        'Dashboard',
        'Data',
        'Export',
        'Function',
        'Live Measurements',
        'Logout',
        'Mycodo Logs',
        'Method',
        'Note',
        'Output',
        'Energy Usage',
        'System Information',
        'Upgrade'
    ]
    assert all(
        x in response for x in navbar_strings), "Not all navbar strings found at '/' endpoint. Found: {body}".format(
        body=response.body)
