# coding=utf-8
"""Tests for reading logs in the web interface and the API."""
import base64
from urllib.parse import quote

import mock
import pytest

from mycodo.tests.software_tests.conftest import login_user
from mycodo.utils.logs import hide_api_keys
from mycodo.utils.logs import tail_lines

SHELL_SEARCH = '"; touch {marker}; "'


@pytest.fixture()
def log_files(tmp_path):
    """A log and its rotated .1 file."""
    log = tmp_path / "daemon.log"
    (tmp_path / "daemon.log.1").write_text("".join(f"old {i}\n" for i in range(5)))
    log.write_text("".join(f"new {i}\n" for i in range(5)))
    return str(log)


def page_token(testapp):
    """The CSRF token the pages send with their requests."""
    import re
    return re.search(r'name="csrf-token" content="([^"]+)"', testapp.get('/live').text).group(1)


def test_tail_lines_reads_rotated_file_first(log_files):
    assert tail_lines(log_files, 7) == "old 3\nold 4\nnew 0\nnew 1\nnew 2\nnew 3\nnew 4\n"


def test_tail_lines_without_rotated_file(tmp_path):
    log = tmp_path / "only.log"
    log.write_text("a\nb\nc\n")
    assert tail_lines(str(log), 2) == "b\nc\n"


KEY_LINES = (
    '127.0.0.1 - - [01/Jan/2027] "GET /api/settings/users?api_key=c2VjcmV0+/8= HTTP/1.1" 200 23 "-" "curl"\n'
    '[error] connect() failed, request: "GET /live?a=1&api_key=c2VjcmV0%2B&b=2 HTTP/1.1", '
    'referrer: "https://mycodo/live?api_key=c2VjcmV0"\n')


def test_tail_lines_hides_api_keys(tmp_path):
    """Also from the search, which could otherwise find out a key one character at a time."""
    log = tmp_path / "access.log"
    log.write_text(KEY_LINES)
    shown = tail_lines(str(log), 10)
    assert 'c2Vj' not in shown and shown.count('api_key=(hidden)') == 3
    assert '/api/settings/users?' in shown and '&b=2 HTTP/1.1"' in shown
    for search_first in (False, True):
        assert tail_lines(str(log), 10, search='api_key=c', search_first=search_first) == ''
    assert hide_api_keys(KEY_LINES) == shown


@pytest.mark.parametrize('conf', ['install/mycodoflask_nginx.conf', 'docker/nginx/nginx.conf'])
def test_the_web_server_logs_no_query(conf):
    """$request, $request_uri and $http_referer have all of the address."""
    import os
    import re
    from mycodo.config import INSTALL_DIRECTORY
    with open(os.path.join(INSTALL_DIRECTORY, conf)) as file:
        text = file.read()
    log_format = re.search(r'log_format\s+(\w+)\s([^;]+);', text)
    assert re.search(r'access_log /var/log/nginx/access.log\s+' + log_format.group(1) + ';', text)
    assert not re.search(r'\$(request|request_uri|args|query_string|http_referer)\b', log_format.group(2))


def test_tail_lines_missing_log(tmp_path):
    assert tail_lines(str(tmp_path / "missing.log"), 10) is None


def test_search_after_tail(log_files):
    """The log viewer searches only the last lines."""
    assert tail_lines(log_files, 3, search="old") == ""
    assert tail_lines(log_files, 3, search="new") == "new 2\nnew 3\nnew 4\n"


def test_search_before_tail(log_files):
    """The PID settings view takes the last matching lines."""
    assert tail_lines(log_files, 2, search="old", search_first=True) == "old 3\nold 4\n"


def test_search_is_plain_text(log_files, tmp_path):
    marker = tmp_path / "marker"
    assert tail_lines(log_files, 10, search=SHELL_SEARCH.format(marker=marker)) == ""
    assert tail_lines(log_files, 10, search=".*") == ""
    assert not marker.exists()


@mock.patch('mycodo.mycodo_flask.routes_authentication.login_log')
def test_log_view_search_is_not_run(_, testapp, log_files, tmp_path):
    marker = tmp_path / "marker"
    login_user(testapp, 'admin', '53CR3t_p4zZW0rD')
    testapp.extra_environ['HTTP_X_CSRFTOKEN'] = page_token(testapp)

    with mock.patch('mycodo.mycodo_flask.routes_page.DAEMON_LOG_FILE', log_files):
        response = testapp.post('/logview', {
            'log': 'log_daemon', 'lines': '30', 'search': SHELL_SEARCH.format(marker=marker)})

    assert response.status_code == 200
    assert not marker.exists()


@mock.patch('mycodo.mycodo_flask.routes_authentication.login_log')
def test_log_view_shows_last_lines(_, testapp, log_files):
    login_user(testapp, 'admin', '53CR3t_p4zZW0rD')
    testapp.extra_environ['HTTP_X_CSRFTOKEN'] = page_token(testapp)

    with mock.patch('mycodo.mycodo_flask.routes_page.DAEMON_LOG_FILE', log_files):
        response = testapp.post('/logview', {'log': 'log_daemon', 'lines': '2', 'search': 'new'})

    assert 'new 3' in response and 'new 4' in response
    assert 'new 2' not in response


def test_api_log_tail(testapp, log_files):
    with mock.patch('mycodo.config.DAEMON_LOG_FILE', log_files):
        response = testapp.get('/api/log/tail/daemon/3', headers={
            'Accept': 'application/vnd.mycodo.v1+json',
            'X-API-KEY': base64.b64encode(b'secret_admin_api_key')})

    assert response.json == {'message': 'new 2\nnew 3\nnew 4\n'}


@mock.patch('mycodo.mycodo_flask.routes_authentication.login_log')
def test_output_mod_escapes_url_values(_, testapp):
    login_user(testapp, 'admin', '53CR3t_p4zZW0rD')

    response = testapp.get('/output_mod/abc/' + quote('<img src=x onerror=alert(1)>', safe='') + '/on/sec/0')

    assert '<img' not in response.text
    assert '&lt;img' in response.text
