# coding=utf-8
"""
The settings database in SQLite's write-ahead log (WAL) mode: how the frontend and
daemon connect, and copying or replacing the database while it's in use.
"""
import sqlite3
import threading
import time
from contextlib import closing

import pytest
from sqlalchemy import create_engine, text

from mycodo.config import SQLITE_BUSY_TIMEOUT, ProdConfig
from mycodo.databases import utils


def journal_mode(path):
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute('PRAGMA journal_mode').fetchone()[0]


@pytest.fixture()
def database(tmp_path):
    """A database file in WAL mode with a table, like mycodo.db once the frontend or daemon started."""
    path = tmp_path / 'mycodo.db'
    with closing(sqlite3.connect(path)) as conn:
        conn.execute('CREATE TABLE t (x TEXT)')
        conn.commit()
    utils.enable_wal(f'sqlite:///{path}')
    return path


def test_enable_wal(database):
    assert journal_mode(database) == 'wal'


@pytest.mark.parametrize('uri', ['sqlite://', 'mysql://user@localhost/mycodo', 'sqlite:////nonexistent/mycodo.db'])
def test_enable_wal_skips_other_databases(uri, tmp_path):
    utils.enable_wal(uri)  # nothing to do, no error, no file created


def test_engines_wait_for_writes(database):
    # session_scope() reuses one engine per database; the frontend's engine has the same timeout
    uri = f'sqlite:///{database}?check_same_thread=False'
    assert utils.get_engine(uri) is utils.get_engine(uri)
    frontend = create_engine(f'sqlite:///{database}', **ProdConfig.SQLALCHEMY_ENGINE_OPTIONS)
    for engine in (utils.get_engine(uri), frontend):
        with engine.connect() as conn:
            assert conn.execute(text('PRAGMA busy_timeout')).scalar() == SQLITE_BUSY_TIMEOUT * 1000
    frontend.dispose()


def test_a_write_waits_for_another_and_reads_dont(database):
    """While the daemon writes, the frontend still reads, and its own write waits instead of failing."""
    writer = sqlite3.connect(database, isolation_level=None, check_same_thread=False)
    writer.execute('BEGIN IMMEDIATE')
    writer.execute("INSERT INTO t VALUES ('daemon')")

    def finish():
        time.sleep(1)
        writer.execute('COMMIT')
    threading.Thread(target=finish).start()

    with utils.session_scope(f'sqlite:///{database}') as session:
        assert session.execute(text('SELECT count(*) FROM t')).scalar() == 0  # doesn't wait
        start = time.time()
        session.execute(text("INSERT INTO t VALUES ('frontend')"))  # waits for the commit
        assert time.time() - start > 0.5
    writer.close()

    with closing(sqlite3.connect(database)) as conn:
        assert sorted(row[0] for row in conn.execute('SELECT x FROM t')) == ['daemon', 'frontend']


def test_copy_database_includes_the_wal(database, tmp_path):
    in_use = sqlite3.connect(database)  # keeps the change in the WAL file
    in_use.execute("INSERT INTO t VALUES ('in the WAL')")
    in_use.commit()
    assert (tmp_path / 'mycodo.db-wal').stat().st_size > 0

    utils.copy_database(database, tmp_path / 'copy.db')
    in_use.close()

    with closing(sqlite3.connect(tmp_path / 'copy.db')) as conn:
        assert conn.execute('SELECT x FROM t').fetchall() == [('in the WAL',)]
    assert journal_mode(tmp_path / 'copy.db') == 'delete'  # a single file


def test_copy_database_needs_the_source(tmp_path):
    with pytest.raises(FileNotFoundError):
        utils.copy_database(tmp_path / 'missing.db', tmp_path / 'copy.db')
    assert not (tmp_path / 'missing.db').exists()


@pytest.mark.parametrize('page_size', [4096, 1024])
def test_replace_database_in_use(database, tmp_path, page_size):
    """Open connections read the new contents; the database stays in WAL mode."""
    in_use = sqlite3.connect(database)
    in_use.execute("INSERT INTO t VALUES ('old')")
    in_use.commit()
    imported = tmp_path / 'imported.db'
    with closing(sqlite3.connect(imported)) as conn:
        conn.execute(f'PRAGMA page_size={page_size}')
        conn.execute('CREATE TABLE t (x TEXT)')
        conn.execute("INSERT INTO t VALUES ('imported')")
        conn.commit()

    utils.replace_database(imported, database)

    assert in_use.execute('SELECT x FROM t').fetchall() == [('imported',)]
    in_use.close()
    assert journal_mode(database) == 'wal'
