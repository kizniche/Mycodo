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
import tempfile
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
# Stage 2 (upgrade_install.sh)
# ---------------------------------------------------------------------------

def stage_on_opt(tmp_path, download):
    """Run stage_on_opt with /opt in tmp_path. Returns the result and its variables."""
    opt = tmp_path / 'opt'
    opt.mkdir(exist_ok=True)
    result = run(['bash', '-c', f'''
        source {SCRIPTS}/upgrade_install.sh
        THIS_MYCODO_DIRECTORY={download} CURRENT_MYCODO_INSTALL_DIRECTORY={opt}
        stage_on_opt
        echo "THIS=$THIS_MYCODO_DIRECTORY"
        echo "STAGING=$STAGING_ON_OPT"
    '''])
    lines = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    return result, opt, lines.get('THIS'), lines.get('STAGING')


def test_a_download_on_another_filesystem_is_staged_on_opt(tmp_path):
    """
    A download in a RAM-backed /tmp (Trixie) moves to /opt's filesystem before anything
    changes, so the virtualenv copy goes to disk and moving it into place is a rename.
    """
    if not os.path.isdir('/dev/shm') or os.stat('/dev/shm').st_dev == os.stat(tmp_path).st_dev:
        pytest.skip('needs /dev/shm on another filesystem than the tests')
    with tempfile.TemporaryDirectory(dir='/dev/shm') as ram:
        download = os.path.join(ram, 'Mycodo-8.20.0')
        os.makedirs(os.path.join(download, 'mycodo'))
        with open(os.path.join(download, 'version'), 'w') as f:
            f.write('new')

        result, opt, this, staging = stage_on_opt(tmp_path, download)

        assert result.returncode == 0, result.stdout
        assert this == staging == str(opt / 'Mycodo-upgrade')
        assert (opt / 'Mycodo-upgrade' / 'version').read_text() == 'new'
        assert not os.path.exists(download)


def test_a_download_on_the_same_filesystem_stays(tmp_path):
    download = tmp_path / 'tmp' / 'Mycodo-8.20.0'
    download.mkdir(parents=True)
    result, _, this, staging = stage_on_opt(tmp_path, download)
    assert result.returncode == 0, result.stdout
    assert (this, staging) == (str(download), '')
    assert download.is_dir()


def test_a_download_staged_on_opt_by_8_20_stays(tmp_path):
    download = tmp_path / 'opt' / 'Mycodo-upgrade'
    download.mkdir(parents=True)
    result, _, this, staging = stage_on_opt(tmp_path, download)
    assert this == staging == str(download)
    assert download.is_dir()


@pytest.mark.parametrize('staged', [True, False])
def test_a_failed_upgrade_removes_its_staging_folder_on_opt(tmp_path, staged):
    """The staging folder on /opt isn't cleared at boot like /tmp, so a failure removes it."""
    install, staging = tmp_path / 'opt' / 'Mycodo', tmp_path / 'opt' / 'Mycodo-upgrade'
    install.mkdir(parents=True)
    staging.mkdir()
    result = run(['bash', '-c', f'''
        source {SCRIPTS}/upgrade_install.sh
        INSTALL_PATH={install} STATUS_FILE={install}/.upgrade STAGING_ON_OPT={staging if staged else ''}
        error_found
    '''])
    assert result.returncode == 1
    assert staging.exists() is not staged


def test_install_stages_on_opt_before_changing_anything():
    """After the free-space check, before the fetch or any change, and cleared once installed."""
    with open(os.path.join(SCRIPTS, 'upgrade_install.sh')) as f:
        script = f.read()
    upgrade = script.index('runSelfUpgrade() {')
    staged = script.index('\n  stage_on_opt\n', upgrade)
    assert script.index('Continuing with the upgrade', upgrade) < staged
    for change in ('fetch-upgrade-files', 'service mycodo stop', 'cp -a "${CURRENT_MYCODO_DIRECTORY}"/env'):
        assert staged < script.index(change, upgrade), change
    swapped = script.index('mv "${THIS_MYCODO_DIRECTORY}" "${INSTALL_PATH}"', upgrade)
    assert swapped < script.index('STAGING_ON_OPT=\n', swapped)


def test_a_failed_check_removes_a_download_on_opt():
    """A version downloaded to /opt/Mycodo-upgrade (8.20) is removed if a pre-upgrade check fails."""
    with open(os.path.join(SCRIPTS, 'upgrade_install.sh')) as f:
        script = f.read()
    upgrade = script.index('runSelfUpgrade() {')
    marked = script.index('    STAGING_ON_OPT="${THIS_MYCODO_DIRECTORY}"\n', upgrade)
    assert marked < script.index('Checking Python version', upgrade)


def test_install_fetches_before_changing_anything():
    """The fetch runs before the daemon is stopped or any file is copied or moved."""
    with open(os.path.join(SCRIPTS, 'upgrade_install.sh')) as f:
        script = f.read()
    upgrade = script.index('runSelfUpgrade() {')  # rollback() above it also stops services
    fetch = script.index('fetch-upgrade-files', upgrade)
    for change in ('service mycodo stop', 'cp -a "${CURRENT_MYCODO_DIRECTORY}"/env', 'mv "${CURRENT_MYCODO_DIRECTORY}"'):
        assert fetch < script.index(change, upgrade), change


def test_install_marks_the_daemon_stopped_until_the_new_version_is_in():
    """Between stopping the daemon and moving the new version in, a failure starts the daemon again."""
    with open(os.path.join(SCRIPTS, 'upgrade_install.sh')) as f:
        script = f.read()
    upgrade = script.index('runSelfUpgrade() {')
    stopped = script.index('service mycodo stop', upgrade)
    marked = script.index('DAEMON_STOPPED=1', upgrade)
    moved = script.index('mv "${THIS_MYCODO_DIRECTORY}" "${INSTALL_PATH}"', upgrade)
    cleared = script.index('DAEMON_STOPPED=\n', moved)
    post = script.index('upgrade_post.sh', moved)
    assert stopped < marked < moved < cleared < post


@pytest.mark.parametrize('daemon_stopped', ['1', ''])
def test_a_failed_upgrade_starts_the_stopped_daemon_again(tmp_path, daemon_stopped):
    install = tmp_path / 'Mycodo'
    install.mkdir()
    result = run(['bash', '-c', f'''
        source {SCRIPTS}/upgrade_install.sh
        service() {{ echo "$*" >> {tmp_path}/services; }}
        INSTALL_PATH={install} STATUS_FILE={install}/.upgrade DAEMON_STOPPED={daemon_stopped}
        error_found
    '''])

    assert result.returncode == 1
    assert (install / '.upgrade').read_text().strip() == '2'
    services = (tmp_path / 'services').read_text().splitlines() if (tmp_path / 'services').exists() else []
    assert services == (['mycodo start'] if daemon_stopped else [])


def test_data_folders_move_only_after_the_swap():
    """
    Camera images and usage reports never go into the download folder, which is in /tmp
    (cleared at boot, or in RAM): they move from the previous version once the new one is in.
    """
    with open(os.path.join(SCRIPTS, 'upgrade_install.sh')) as f:
        script = f.read()
    upgrade = script.index('runSelfUpgrade() {')
    assert 'cameras' not in script[upgrade:script.index('mv "${THIS_MYCODO_DIRECTORY}" "${INSTALL_PATH}"', upgrade)]
    swapped = script.index('mv "${THIS_MYCODO_DIRECTORY}" "${INSTALL_PATH}"', upgrade)
    assert script.index('move_data "${BACKUP_DIR}" "${INSTALL_PATH}"', upgrade) > swapped


def test_move_data(tmp_path):
    """The data folders move from the previous version, and never over a folder already there."""
    backup, install = tmp_path / 'backup', tmp_path / 'Mycodo'
    (backup / 'cameras').mkdir(parents=True)
    (backup / 'cameras' / 'image.jpg').write_text('jpg')
    (backup / 'output_usage_reports').mkdir()
    (backup / 'output_usage_reports' / 'old.csv').write_text('old')
    (install / 'output_usage_reports').mkdir(parents=True)

    result = run(['bash', '-c', f'''
        source {SCRIPTS}/upgrade_install.sh
        move_data {backup} {install}
    '''])

    assert result.returncode == 0, result.stdout
    assert (install / 'cameras' / 'image.jpg').read_text() == 'jpg'
    assert not (backup / 'cameras').exists()
    assert (backup / 'output_usage_reports' / 'old.csv').exists()  # not moved over the existing one
    assert not (install / 'output_usage_reports' / 'output_usage_reports').exists()
    assert f"Not moving output_usage_reports: {install} already has one. It's still in {backup}." in result.stdout


def templates_dir(install):
    return install / 'mycodo' / 'mycodo_flask' / 'templates'


def test_generated_templates_are_copied_to_the_new_version(tmp_path):
    """
    The web interface that's running renders pages from the new version's files until
    stage 3 restarts it, so the layout and widget templates it generated must be there.
    """
    old, new = tmp_path / 'old', tmp_path / 'new'
    (templates_dir(old) / 'user_templates').mkdir(parents=True)
    (templates_dir(old) / 'layout.html').write_text('layout')
    (templates_dir(old) / 'user_templates' / 'widget_body.html').write_text('widget')
    templates_dir(new).mkdir(parents=True)

    result = run(['bash', '-c', f'source {SCRIPTS}/upgrade_install.sh; copy_generated_templates {old} {new}'])

    assert result.returncode == 0, result.stdout + result.stderr
    assert (templates_dir(new) / 'layout.html').read_text() == 'layout'
    assert (templates_dir(new) / 'user_templates' / 'widget_body.html').read_text() == 'widget'


def test_generated_templates_that_dont_exist_are_skipped(tmp_path):
    old, new = tmp_path / 'old', tmp_path / 'new'
    templates_dir(old).mkdir(parents=True)
    templates_dir(new).mkdir(parents=True)

    result = run(['bash', '-c', f'source {SCRIPTS}/upgrade_install.sh; copy_generated_templates {old} {new}'])

    assert result.returncode == 0, result.stdout + result.stderr
    assert os.listdir(templates_dir(new)) == []


def test_generated_templates_are_copied_before_the_swap():
    with open(os.path.join(SCRIPTS, 'upgrade_install.sh')) as f:
        script = f.read()
    upgrade = script.index('runSelfUpgrade() {')
    copied = script.index('copy_generated_templates "${CURRENT_MYCODO_DIRECTORY}" "${THIS_MYCODO_DIRECTORY}"', upgrade)
    swapped = script.index('mv "${THIS_MYCODO_DIRECTORY}" "${INSTALL_PATH}"', upgrade)
    assert copied < swapped


def test_rollback_restores_the_previous_version(tmp_path):
    install, backups = tmp_path / 'opt' / 'Mycodo', tmp_path / 'backups'
    backup_dir = backups / 'Mycodo-backup-old'
    (backup_dir / 'mycodo' / 'scripts').mkdir(parents=True)
    (backup_dir / 'version').write_text('old')
    write_script(str(backup_dir / 'mycodo' / 'scripts' / 'upgrade_commands.sh'),
                 f'echo "$1" >> {tmp_path}/restore_steps\n')
    install.mkdir(parents=True)
    (install / 'version').write_text('new, failed')
    # Camera images moved into the new version after the swap
    (install / 'cameras').mkdir()
    (install / 'cameras' / 'image.jpg').write_text('jpg')

    result = run(['bash', '-c', f'''
        source {SCRIPTS}/upgrade_install.sh
        service() {{ :; }}
        INSTALL_PATH={install} STATUS_FILE={install}/.upgrade BACKUP_PATH={backups}
        BACKUP_DIR={backup_dir} NOW=now THIS_VERSION=9.9.9 CURRENT_VERSION=8.0.0
        rollback
    '''])

    assert result.returncode == 1  # the upgrade still ends with an error
    assert (install / 'version').read_text() == 'old'
    assert (install / 'cameras' / 'image.jpg').read_text() == 'jpg'
    assert (backups / 'Mycodo-failed-upgrade-now-9.9.9' / 'version').read_text() == 'new, failed'
    assert not (backups / 'Mycodo-failed-upgrade-now-9.9.9' / 'cameras').exists()
    assert (install / '.upgrade').read_text().strip() == '2'
    assert (tmp_path / 'restore_steps').read_text().split() == [
        'update-mycodo-startup-script', 'web-server-update', 'restart-daemon', 'web-server-restart']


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


def test_the_upgrade_keeps_the_previous_versions_ports():
    """After the swap and before stage 3 enables the web server, from the previous version's config."""
    with open(os.path.join(SCRIPTS, 'upgrade_install.sh')) as f:
        script = f.read()
    upgrade = script.index('runSelfUpgrade() {')
    swapped = script.index('mv "${THIS_MYCODO_DIRECTORY}" "${INSTALL_PATH}"', upgrade)
    ports = script.index('web-server-ports "${BACKUP_DIR}"/install/mycodoflask_nginx.conf', upgrade)
    post = script.index('upgrade_post.sh', swapped)
    assert swapped < ports < post


@pytest.mark.parametrize('created', [True, False])
def test_a_rollback_removes_a_ports_file_the_upgrade_created(tmp_path, created):
    """The previous version doesn't use it. A ports file from before the upgrade stays."""
    install, backups = tmp_path / 'opt' / 'Mycodo', tmp_path / 'backups'
    backup_dir = backups / 'Mycodo-backup-old'
    (backup_dir / 'mycodo' / 'scripts').mkdir(parents=True)
    write_script(str(backup_dir / 'mycodo' / 'scripts' / 'upgrade_commands.sh'), ':\n')
    install.mkdir(parents=True)
    ports_file = tmp_path / 'mycodoflask_ports.conf'
    ports_file.write_text('listen 8099;\n')

    run(['bash', '-c', f'''
        source {SCRIPTS}/upgrade_install.sh
        service() {{ :; }}
        INSTALL_PATH={install} STATUS_FILE={install}/.upgrade BACKUP_PATH={backups}
        BACKUP_DIR={backup_dir} NOW=now THIS_VERSION=9.9.9 CURRENT_VERSION=8.0.0
        NGINX_PORTS_FILE={ports_file} NGINX_PORTS_CREATED={'1' if created else ''}
        rollback
    '''])

    assert ports_file.exists() is not created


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
