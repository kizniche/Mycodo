# coding=utf-8
"""Tests for the database migrations."""
import logging.config
import os
import shutil
import sys

import mock
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

from mycodo.config import ALEMBIC_VERSION, INSTALL_DIRECTORY
from mycodo.mycodo_flask.extensions import db

ALEMBIC_DIRECTORY = os.path.join(INSTALL_DIRECTORY, 'alembic_db')
FIXTURES = os.path.join(os.path.dirname(__file__), 'fixtures')

# Fresh default database made by Mycodo 8.15.13 (alembic 16b28ef31b5b), no users.
# The migrations are reset at major versions, so replace this fixture at 9.0.
OLD_DATABASE = os.path.join(FIXTURES, 'mycodo-8.15.13.db')


def alembic_config(database):
    config = Config(os.path.join(ALEMBIC_DIRECTORY, 'alembic.ini'))
    config.set_main_option('script_location', os.path.join(ALEMBIC_DIRECTORY, 'alembic'))
    config.set_main_option('sqlalchemy.url', f'sqlite:///{database}')
    return config


def test_single_head_matches_alembic_version():
    """A migration with the wrong parent, or a forgotten ALEMBIC_VERSION update, fails here."""
    script = ScriptDirectory.from_config(alembic_config('unused.db'))
    assert script.get_heads() == [ALEMBIC_VERSION]


def test_upgrade_old_database_to_head(tmp_path):
    """Upgrade an 8.15.13 database through every newer migration."""
    database = tmp_path / 'mycodo.db'
    shutil.copy(OLD_DATABASE, database)

    # Migrations record post-upgrade steps in a file in the install directory
    if INSTALL_DIRECTORY not in sys.path:
        sys.path.append(INSTALL_DIRECTORY)
    from alembic_db import alembic_post_utils

    # env.py would replace the logging configuration of the whole test process
    with mock.patch.object(alembic_post_utils, 'ALEMBIC_UPGRADE_POST', str(tmp_path / 'post')), \
            mock.patch.object(logging.config, 'fileConfig'):
        command.upgrade(alembic_config(database), 'head')

    engine = create_engine(f'sqlite:///{database}')
    with engine.connect() as connection:
        version = connection.execute(text('SELECT version_num FROM alembic_version')).scalar()
    assert version == ALEMBIC_VERSION

    # Every table and column of the current models exists after the upgrade
    import mycodo.databases.models  # noqa: F401 (registers the models)
    inspector = inspect(engine)
    missing = []
    for table in db.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            missing.append(table.name)
            continue
        columns = {column['name'] for column in inspector.get_columns(table.name)}
        missing.extend(f'{table.name}.{column.name}' for column in table.columns if column.name not in columns)
    engine.dispose()
    assert not missing, f'Missing after upgrade: {missing}'


def upgrade(database, revision, tmp_path):
    """Upgrade a database to a revision, as test_upgrade_old_database_to_head does."""
    if INSTALL_DIRECTORY not in sys.path:
        sys.path.append(INSTALL_DIRECTORY)
    from alembic_db import alembic_post_utils
    with mock.patch.object(alembic_post_utils, 'ALEMBIC_UPGRADE_POST', str(tmp_path / 'post')), \
            mock.patch.object(logging.config, 'fileConfig'):
        command.upgrade(alembic_config(database), revision)


def test_api_keys_and_reset_codes_are_hashed(tmp_path):
    """Keys and reset codes stored before 1976043ed2e5 keep working: they're replaced by their hash."""
    import hashlib
    database = tmp_path / 'mycodo.db'
    shutil.copy(OLD_DATABASE, database)
    upgrade(database, '345a5f0b0349', tmp_path)
    engine = create_engine(f'sqlite:///{database}')
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO users (unique_id, name, api_key, password_reset_code) VALUES "
            "('u1', 'with_key', :key, 'ResetCode123'), ('u2', 'without', NULL, NULL)"),
            {'key': b'\x00\x01raw api key'})
    engine.dispose()

    upgrade(database, '1976043ed2e5', tmp_path)

    engine = create_engine(f'sqlite:///{database}')
    with engine.connect() as connection:
        with_key = connection.execute(text(
            "SELECT api_key, password_reset_code FROM users WHERE name = 'with_key'")).one()
        without = connection.execute(text(
            "SELECT api_key, password_reset_code FROM users WHERE name = 'without'")).one()
    engine.dispose()
    assert with_key == (hashlib.sha256(b'\x00\x01raw api key').digest(),
                        hashlib.sha256(b'ResetCode123').hexdigest())
    assert without == (None, None)
