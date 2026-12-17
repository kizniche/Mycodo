# coding=utf-8
"""
Tests for the upgrade scripts, run as root (the scripts refuse otherwise) in
temporary folders, with stub commands in place of apt, pip and Mycodo's
upgrade commands. CI runs them in the scripts job with sudo.

    sudo python -m pytest mycodo/tests/script_tests
"""
import os
import re
import shutil
import sqlite3
import subprocess
import textwrap
from contextlib import closing

import pytest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
SCRIPTS = os.path.join(REPO, 'mycodo', 'scripts')

pytestmark = pytest.mark.skipif(os.geteuid() != 0, reason="the upgrade scripts must run as root")


def write_script(path, body):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write('#!/bin/bash\n' + textwrap.dedent(body))
    os.chmod(path, 0o755)


def run(command, **kwargs):
    return subprocess.run(command, capture_output=True, text=True, timeout=120, **kwargs)


# ---------------------------------------------------------------------------
# Stage 3 (upgrade_post.sh): critical and optional steps
# ---------------------------------------------------------------------------

@pytest.fixture()
def post_install(tmp_path):
    """An install folder with the real upgrade_post.sh and a stub upgrade_commands.sh."""
    install = tmp_path / 'Mycodo'
    (install / 'mycodo' / 'scripts').mkdir(parents=True)
    shutil.copy(os.path.join(SCRIPTS, 'upgrade_post.sh'), install / 'mycodo' / 'scripts')
    # Records each step, and fails the one named in FAIL_STEP
    write_script(str(install / 'mycodo' / 'scripts' / 'upgrade_commands.sh'), f'''
        echo "$1" >> {tmp_path}/steps
        [ "$1" != "${{FAIL_STEP}}" ]
    ''')
    return install


def run_post(install, fail_step=''):
    result = run(['bash', str(install / 'mycodo' / 'scripts' / 'upgrade_post.sh')],
                 env={**os.environ, 'FAIL_STEP': fail_step})
    steps_file = install.parent / 'steps'
    steps = steps_file.read_text().split() if steps_file.exists() else []
    return result, steps


def test_post_runs_every_step(post_install):
    result, steps = run_post(post_install)

    assert result.returncode == 0, result.stdout
    assert steps[0] == 'initialize' and steps[-1] == 'web-server-connect'
    assert 'update-dependencies' in steps


def test_post_stops_at_a_critical_step(post_install):
    result, steps = run_post(post_install, 'update-alembic')

    assert result.returncode == 1
    assert steps[-1] == 'update-alembic'  # nothing after it ran
    assert "upgrade step 'update-alembic' failed" in result.stdout


def test_post_continues_after_an_optional_step(post_install):
    result, steps = run_post(post_install, 'update-dependencies')

    assert result.returncode == 0, result.stdout
    assert steps[-1] == 'web-server-connect'
    assert 'these optional steps failed: update-dependencies' in result.stdout


# ---------------------------------------------------------------------------
# Fetching before stage 2 (upgrade_commands.sh fetch-upgrade-files)
# ---------------------------------------------------------------------------

@pytest.fixture()
def fetch(tmp_path):
    """The real upgrade_commands.sh in a release folder, with apt and pip stubbed."""
    release = tmp_path / 'Mycodo-new'
    (release / 'mycodo' / 'scripts').mkdir(parents=True)
    (release / 'install').mkdir()
    shutil.copy(os.path.join(SCRIPTS, 'upgrade_commands.sh'), release / 'mycodo' / 'scripts')
    (release / 'install' / 'requirements.txt').write_text('example==1.0\n')
    bin_dir = tmp_path / 'bin'
    # apt and the current install's Python fail where told to, and log their arguments
    write_script(str(bin_dir / 'apt'), f'''
        echo "apt $*" >> {tmp_path}/calls
        if [ -n "${{APT_FAILS}}" ] && [[ "$*" == "-o Acquire::Retries=5 ${{APT_FAILS}}"* ]]; then exit 100; fi
    ''')
    python = tmp_path / 'python'
    write_script(str(python), f'''
        echo "python $*" >> {tmp_path}/calls
        if [ -n "${{PIP_FAILS}}" ]; then exit 1; fi
    ''')
    cache = tmp_path / 'cache'

    def run_fetch(apt_fails='', pip_fails=''):
        env = {**os.environ, 'PATH': f'{bin_dir}:{os.environ["PATH"]}',
               'MYCODO_UPGRADE_CACHE_DIR': str(cache), 'APT_FAILS': apt_fails, 'PIP_FAILS': pip_fails}
        result = run(['bash', str(release / 'mycodo' / 'scripts' / 'upgrade_commands.sh'),
                      'fetch-upgrade-files', str(python)], env=env)
        calls = (tmp_path / 'calls').read_text().splitlines() if (tmp_path / 'calls').exists() else []
        return result, calls

    return run_fetch, release, cache


def test_fetch_downloads_apt_and_python_packages(fetch):
    run_fetch, release, cache = fetch
    result, calls = run_fetch()

    assert result.returncode == 0, result.stdout
    assert calls[0] == 'apt -o Acquire::Retries=5 update -y'
    assert calls[1].startswith('apt -o Acquire::Retries=5 install -y --download-only ')
    assert calls[2] == (f'python -m pip download --retries 5 --timeout 60 -d {cache}/pip '
                        f'-r {release}/install/requirements.txt')
    assert (cache / 'pip').is_dir()


@pytest.mark.parametrize('apt_fails, pip_fails, message', [
    ('update -y', '', 'Could not update the apt package lists'),
    ('install -y --download-only', '', 'Could not download apt packages'),
    ('', 'yes', 'Could not download Python packages from PyPI (pypi.org) or piwheels'),
])
def test_fetch_failure_names_the_source(fetch, apt_fails, pip_fails, message):
    run_fetch, _, _ = fetch
    result, _ = run_fetch(apt_fails, pip_fails)

    assert result.returncode == 1
    assert message in result.stdout


# ---------------------------------------------------------------------------
# Copying the databases in use, for upgrades and backups (copy-databases)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('copy_with', ['sqlite3', 'cp'])
def test_copy_databases_includes_changes_still_in_the_wal(tmp_path, copy_with):
    current, new = tmp_path / 'current', tmp_path / 'new'
    current.mkdir()
    new.mkdir()
    env = dict(os.environ)
    if copy_with == 'sqlite3':
        if not shutil.which('sqlite3'):
            pytest.skip('the sqlite3 command is not installed')
    else:
        # A PATH without the sqlite3 command
        bin_dir = tmp_path / 'bin'
        bin_dir.mkdir()
        for command in ('basename', 'chmod', 'chown', 'cp', 'dirname', 'rm'):
            os.symlink(shutil.which(command), bin_dir / command)
        env['PATH'] = str(bin_dir)
    in_use = sqlite3.connect(current / 'mycodo.db')  # the web interface keeps running
    in_use.execute('PRAGMA journal_mode=WAL')
    in_use.execute('CREATE TABLE t (x TEXT)')
    in_use.execute("INSERT INTO t VALUES ('in the WAL')")
    in_use.commit()
    assert (current / 'mycodo.db-wal').stat().st_size > 0
    os.chown(current / 'mycodo.db', 1000, 1000)  # like the mycodo user's
    os.chmod(current / 'mycodo.db', 0o664)

    result = run(['/bin/bash', os.path.join(SCRIPTS, 'upgrade_commands.sh'), 'copy-databases',
                  str(current), str(new)], env=env)
    in_use.close()

    assert result.returncode == 0, result.stdout
    with closing(sqlite3.connect(new / 'mycodo.db')) as conn:
        assert conn.execute('SELECT x FROM t').fetchall() == [('in the WAL',)]
    copied = os.stat(new / 'mycodo.db')
    assert (copied.st_uid, copied.st_gid, copied.st_mode & 0o777) == (1000, 1000, 0o664)


@pytest.mark.parametrize('command', ['upgrade-release-wipe', 'upgrade-release-major'])
def test_upgrade_to_a_new_major_version_is_refused(command):
    """A new major version is a new install: neither command downloads or changes anything."""
    result = run(['/bin/bash', os.path.join(SCRIPTS, 'upgrade_commands.sh'), command, '9'])
    assert result.returncode == 1
    assert 'Mycodo 9 is a new install, not an upgrade' in result.stdout
    assert 'Downloading' not in result.stdout


# ---------------------------------------------------------------------------
# Stage 2 (upgrade_install.sh): Mycodo 9 refuses to upgrade 8.x and older
# ---------------------------------------------------------------------------

def refuse_upgrade(tmp_path, download, root_link_to=None):
    """Run the refusal from a copy in a download folder, with Mycodo 8.19.0 installed in
    tmp_path/opt/Mycodo (or root_link_to). Never the real /var/mycodo-root."""
    install = tmp_path / 'opt' / 'Mycodo'
    (install / 'mycodo').mkdir(parents=True, exist_ok=True)
    (install / 'mycodo' / 'config.py').write_text("MYCODO_VERSION = '8.19.0'\n")
    (install / '.upgrade').write_text('1')
    (download / 'mycodo' / 'scripts').mkdir(parents=True, exist_ok=True)
    shutil.copy(os.path.join(SCRIPTS, 'upgrade_install.sh'), download / 'mycodo' / 'scripts')
    root_link = tmp_path / 'mycodo-root'
    root_link.symlink_to(root_link_to or install)
    result = run(['bash', '-c', f'''
        source {download}/mycodo/scripts/upgrade_install.sh
        ROOT_LINK={root_link}
        refuse_upgrade
    '''])
    return result, install


def test_an_upgrade_from_8_is_refused_and_changes_nothing(tmp_path):
    """8.19 and older download master to /tmp and run this file from it."""
    download = tmp_path / 'tmp' / 'Mycodo-master'
    result, install = refuse_upgrade(tmp_path, download)

    assert result.returncode == 1
    assert 'Mycodo 9 is a new install, not an upgrade' in result.stdout
    assert 'Nothing was changed: Mycodo 8.19.0 is still installed and running.' in result.stdout
    assert f'FORCE_UPGRADE_MASTER = True in {install}/mycodo/config.py' in result.stdout
    assert f'Delete {install}/.upgrade' in result.stdout
    assert (install / '.upgrade').read_text().strip() == '2'
    assert (install / 'mycodo' / 'config.py').read_text() == "MYCODO_VERSION = '8.19.0'\n"
    assert sorted(os.listdir(install)) == ['.upgrade', 'mycodo']
    # Left in /tmp, like any download that fails a check: cleared at boot, replaced by the next one
    assert download.exists()


def test_a_download_next_to_the_install_is_removed(tmp_path):
    """8.20 and later download to Mycodo-upgrade next to the install, which isn't cleared at boot."""
    download = tmp_path / 'opt' / 'Mycodo-upgrade'
    result, install = refuse_upgrade(tmp_path, download)

    assert result.returncode == 1
    assert not download.exists()
    assert (install / 'mycodo' / 'config.py').exists()
    assert (install / '.upgrade').read_text().strip() == '2'


def test_the_installed_version_is_never_changed(tmp_path):
    """Run from the installed version itself (even named Mycodo-upgrade): nothing is changed or removed."""
    installed = tmp_path / 'opt' / 'Mycodo-upgrade'
    (installed / 'mycodo').mkdir(parents=True)
    (installed / '.upgrade').write_text('0')
    result, _ = refuse_upgrade(tmp_path, installed, root_link_to=installed)

    assert result.returncode == 1
    assert 'Cannot perform upgrade to the Mycodo instance already installed' in result.stdout
    assert 'Mycodo 9 is a new install' not in result.stdout
    assert (installed / '.upgrade').read_text() == '0'
    assert (installed / 'mycodo' / 'scripts' / 'upgrade_install.sh').exists()


# ---------------------------------------------------------------------------
# Web interface ports and the connection check
# ---------------------------------------------------------------------------

def web_server_ports(tmp_path, *args):
    """Run upgrade_commands.sh web-server-ports with the ports file in tmp_path."""
    ports_file = tmp_path / 'mycodoflask_ports.conf'
    result = run(['/bin/bash', os.path.join(SCRIPTS, 'upgrade_commands.sh'), 'web-server-ports', *args],
                 env={**os.environ, 'MYCODO_NGINX_PORTS_FILE': str(ports_file)})
    return result, ports_file


def listen_lines(ports_file):
    return [line for line in ports_file.read_text().splitlines() if line.startswith('listen')]


def test_a_new_install_gets_the_standard_ports(tmp_path):
    result, ports_file = web_server_ports(tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert listen_lines(ports_file) == ['listen 80;', 'listen 443 ssl;']


def test_ports_changed_in_an_older_install_are_kept(tmp_path):
    """Before 8.20.1 the ports were in install/mycodoflask_nginx.conf, which the upgrade replaces."""
    old_conf = tmp_path / 'old_nginx.conf'
    old_conf.write_text('server {\n'
                        '    listen 8099;\n'
                        '    listen 8443 ssl;  # other websites use 443\n'
                        '    # listen 80;\n'
                        '    client_max_body_size 30M;\n'
                        '}\n')

    result, ports_file = web_server_ports(tmp_path, str(old_conf))

    assert result.returncode == 0, result.stdout + result.stderr
    assert listen_lines(ports_file) == ['listen 8099;', 'listen 8443 ssl;']


def test_an_older_config_without_listen_lines_gets_the_standard_ports(tmp_path):
    old_conf = tmp_path / 'old_nginx.conf'
    old_conf.write_text('server {\n    include /etc/nginx/mycodoflask_ports.conf;\n}\n')

    result, ports_file = web_server_ports(tmp_path, str(old_conf))

    assert result.returncode == 0, result.stdout + result.stderr
    assert listen_lines(ports_file) == ['listen 80;', 'listen 443 ssl;']


def test_the_ports_file_is_never_replaced(tmp_path):
    (tmp_path / 'mycodoflask_ports.conf').write_text('listen 8099;\n')
    old_conf = tmp_path / 'old_nginx.conf'
    old_conf.write_text('server {\n    listen 80;\n}\n')

    result, ports_file = web_server_ports(tmp_path, str(old_conf))

    assert result.returncode == 0, result.stdout + result.stderr
    assert ports_file.read_text() == 'listen 8099;\n'


def test_the_nginx_config_takes_its_ports_from_the_ports_file():
    with open(os.path.join(REPO, 'install', 'mycodoflask_nginx.conf')) as f:
        conf = f.read()
    assert 'include /etc/nginx/mycodoflask_ports.conf;' in conf
    assert not re.search(r'^\s*listen\s', conf, re.MULTILINE)


def test_the_connection_check_goes_through_the_web_interface_socket(tmp_path):
    """Not through nginx, so it works whatever ports nginx uses and whatever other websites answer on 80."""
    bin_dir = tmp_path / 'bin'
    write_script(str(bin_dir / 'curl'), f'echo "$@" > {tmp_path}/curl_args\n')

    result = run(['/bin/bash', os.path.join(SCRIPTS, 'upgrade_commands.sh'), 'web-server-connect'],
                 env={**os.environ, 'PATH': f'{bin_dir}:{os.environ["PATH"]}'})

    assert result.returncode == 0, result.stdout + result.stderr
    assert '--unix-socket /usr/local/mycodoflask.sock http://localhost/' in (tmp_path / 'curl_args').read_text()


# ---------------------------------------------------------------------------
# Module dependency installs (dependencies.sh)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('install_id, module_constraints', [
    ('smbus2', True),                                    # a package name: constraints.txt version
    ('git+https://github.com/x/y.git', False),           # a URL, e.g. RPi Power Monitor (#1399)
    ('mypackage==1.0', False),                           # a custom module's own pin
])
def test_dependency_install_keeps_mycodo_packages(tmp_path, install_id, module_constraints):
    install = tmp_path / 'Mycodo'
    (install / 'mycodo' / 'scripts').mkdir(parents=True)
    (install / 'install').mkdir()
    shutil.copy(os.path.join(SCRIPTS, 'dependencies.sh'), install / 'mycodo' / 'scripts')
    (install / 'install' / 'constraints.txt').write_text('smbus2==0.4.1\n')
    # The Python in Mycodo's env: prints Mycodo's versions, records pip's arguments
    write_script(str(install / 'env' / 'bin' / 'python'), f'''
        if [ "$2" == "mycodo.utils.pip_constraints" ]; then echo "requests==2.34.2"; exit 0; fi
        for arg in "$@"; do case "$arg" in /tmp/*.txt) cp "$arg" {tmp_path}/core.txt ;; esac; done
        echo "$*" >> {tmp_path}/pip_calls
    ''')
    os.symlink('python', install / 'env' / 'bin' / 'python3')

    result = run(['bash', str(install / 'mycodo' / 'scripts' / 'dependencies.sh'), 'pip-pypi', install_id])

    assert result.returncode == 0, result.stdout
    call = (tmp_path / 'pip_calls').read_text().strip()
    assert call.endswith(install_id)
    assert (tmp_path / 'core.txt').read_text().strip() == 'requests==2.34.2'  # Mycodo's versions were passed
    assert (f'-c {install}/install/constraints.txt' in call) == module_constraints
