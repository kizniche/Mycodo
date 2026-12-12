# coding=utf-8
"""
Settings export and import (Configure > Export/Import): a settings export,
imported again, gives back the same configuration and custom modules. The v9
importer depends on this export.

Files are in temporary folders; the commands that stop and restart Mycodo and
upgrade the imported database are replaced by fakes.
"""
import io
import os
import sqlite3
import zipfile
from types import SimpleNamespace

import mock
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from mycodo.config import ALEMBIC_VERSION, MYCODO_VERSION
from mycodo.databases.models import Dashboard, Input, Output, User, Widget
from mycodo.mycodo_flask.extensions import db
from mycodo.mycodo_flask.utils import utils_export
from mycodo.utils import tools

CUSTOM_DIRS = ('PATH_FUNCTIONS_CUSTOM', 'PATH_ACTIONS_CUSTOM', 'PATH_INPUTS_CUSTOM',
               'PATH_OUTPUTS_CUSTOM', 'PATH_WIDGETS_CUSTOM', 'PATH_USER_SCRIPTS',
               'PATH_TEMPLATE_USER', 'PATH_PYTHON_CODE_USER')


def make_database(path, configure):
    """A settings database file with Mycodo's tables, changed by configure(session)."""
    engine = create_engine(f'sqlite:///{path}')
    db.metadata.create_all(engine)
    with Session(engine) as session:
        configure(session)
        session.commit()
    engine.dispose()


def configured(session):
    session.add_all([
        Input(name='Greenhouse Temperature', device='BME280', period=30.0),
        Output(name='Heater', output_type='wired'),
        User(name='grower', email='grower@example.com', role_id=1, password_hash=b'x'),
    ])
    session.flush()
    dashboard = Dashboard(name='Greenhouse')
    session.add(dashboard)
    session.flush()
    session.add(Widget(dashboard_id=dashboard.unique_id, name='Temperature', graph_type='widget_gauge_angular'))


def other(session):
    session.add(Input(name='Something else', device='DS18B20', period=60.0))


def contents(path):
    """Every row of every table, to compare two databases."""
    with sqlite3.connect(path) as conn:
        tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {table: sorted(map(repr, conn.execute(f'SELECT * FROM "{table}"').fetchall()))
                for table in tables}


@pytest.fixture()
def install(app, tmp_path, monkeypatch):
    """A Mycodo install in a temporary folder: database, custom module folders, logs."""
    paths = SimpleNamespace(
        root=tmp_path,
        database=tmp_path / 'databases' / 'mycodo.db',
        custom={name: tmp_path / 'custom' / name for name in CUSTOM_DIRS})
    paths.database.parent.mkdir()
    for folder in paths.custom.values():
        folder.mkdir(parents=True)

    for module in (tools, utils_export):
        monkeypatch.setattr(module, 'SQL_DATABASE_MYCODO', str(paths.database), raising=False)
        for name, folder in paths.custom.items():
            monkeypatch.setattr(module, name, str(folder), raising=False)
    monkeypatch.setattr(utils_export, 'DATABASE_PATH', str(paths.database.parent))
    monkeypatch.setattr(utils_export, 'INSTALL_DIRECTORY', str(tmp_path))
    monkeypatch.setattr(utils_export, 'IMPORT_LOG_FILE', str(tmp_path / 'import.log'))
    monkeypatch.setattr(utils_export, 'DOCKER_CONTAINER', False)
    # The real ones chown to the mycodo user and run Mycodo's root commands
    monkeypatch.setattr(utils_export, 'assure_path_exists', lambda path: os.makedirs(path, exist_ok=True) or path)
    paths.commands = mock.Mock(return_value=('', '', 0))
    monkeypatch.setattr(utils_export, 'cmd_output', paths.commands)
    paths.finish_thread = mock.patch.object(utils_export.threading, 'Thread').start()
    yield paths
    mock.patch.stopall()


def upload(data, filename):
    def save(path):
        with open(path, 'wb') as f:
            f.write(data)
    return SimpleNamespace(settings_import_file=SimpleNamespace(
        data=SimpleNamespace(filename=filename, save=save)))


def export_name(version=MYCODO_VERSION):
    return f'Mycodo_{version}_Settings_{ALEMBIC_VERSION}_testhost_2026-12-07_12-00-00.zip'


def exported(install):
    status, data = tools.create_settings_export()
    assert status == 0
    return data.getvalue()


def test_export_contains_database_and_custom_modules(install):
    make_database(install.database, configured)
    (install.custom['PATH_INPUTS_CUSTOM'] / 'my_sensor.py').write_text('INPUT_INFORMATION = {}')

    names = zipfile.ZipFile(io.BytesIO(exported(install))).namelist()

    assert 'mycodo.db' in names
    assert 'custom_inputs/my_sensor.py' in names


def test_export_includes_changes_still_in_the_wal(install, tmp_path):
    make_database(install.database, other)
    in_use = sqlite3.connect(install.database)  # the web interface or daemon, in WAL mode
    in_use.execute('PRAGMA journal_mode=WAL')
    in_use.execute("UPDATE input SET name = 'Changed just before exporting'")
    in_use.commit()
    assert install.database.with_name('mycodo.db-wal').stat().st_size > 0

    zipfile.ZipFile(io.BytesIO(exported(install))).extract('mycodo.db', tmp_path / 'export')
    in_use.close()

    assert 'Changed just before exporting' in str(contents(tmp_path / 'export' / 'mycodo.db'))


def test_import_into_a_database_in_use(install):
    """The web interface keeps its connection: it reads the imported settings, still in WAL mode."""
    make_database(install.database, configured)
    expected = contents(install.database)
    data = exported(install)
    install.database.unlink()
    make_database(install.database, other)
    in_use = sqlite3.connect(install.database)
    in_use.execute('PRAGMA journal_mode=WAL')
    in_use.execute("UPDATE input SET name = 'Only in the WAL'")
    in_use.commit()

    assert utils_export.import_settings(upload(data, export_name())) is True

    assert in_use.execute('SELECT name FROM input').fetchall() == [('Greenhouse Temperature',)]
    assert in_use.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
    in_use.close()
    assert contents(install.database) == expected
    # The backup has the change that was only in the WAL file
    backups = [p for p in install.database.parent.iterdir() if '.backup_' in p.name]
    assert len(backups) == 1 and 'Only in the WAL' in str(contents(backups[0]))


def test_import_restores_exported_settings(install):
    make_database(install.database, configured)
    (install.custom['PATH_INPUTS_CUSTOM'] / 'my_sensor.py').write_text('INPUT_INFORMATION = {}')
    expected = contents(install.database)
    data = exported(install)

    # Change everything, then import the export
    install.database.unlink()
    make_database(install.database, other)
    (install.custom['PATH_INPUTS_CUSTOM'] / 'my_sensor.py').unlink()
    (install.custom['PATH_OUTPUTS_CUSTOM'] / 'not_exported.py').write_text('')

    assert utils_export.import_settings(upload(data, export_name())) is True

    assert contents(install.database) == expected
    assert (install.custom['PATH_INPUTS_CUSTOM'] / 'my_sensor.py').read_text() == 'INPUT_INFORMATION = {}'
    assert not (install.custom['PATH_OUTPUTS_CUSTOM'] / 'not_exported.py').exists()
    # The replaced database is kept as a backup
    backups = [p for p in install.database.parent.iterdir() if '.backup_' in p.name]
    assert len(backups) == 1 and 'Something else' in str(contents(backups[0]))
    # Then the daemon is stopped before the database is replaced, and the upgrade runs in the background
    assert 'daemon_stop' in install.commands.call_args_list[0].args[0]
    install.finish_thread.assert_called_once()


@pytest.mark.parametrize('case', ['wrong name', 'newer version', 'no database'])
def test_bad_imports_leave_the_database_alone(install, case):
    make_database(install.database, other)
    before = contents(install.database)
    if case == 'no database':
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as z:
            z.writestr('readme.txt', 'no database here')
        data, name = buffer.getvalue(), export_name()
    else:
        data = b'not used'
        name = 'settings.zip' if case == 'wrong name' else export_name('99.0.0')

    assert utils_export.import_settings(upload(data, name)) is not True

    assert contents(install.database) == before
    assert not [p for p in install.database.parent.iterdir() if '.backup_' in p.name]
    install.commands.assert_not_called()
    install.finish_thread.assert_not_called()
