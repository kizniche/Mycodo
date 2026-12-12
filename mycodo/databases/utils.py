# coding=utf-8
import logging
import os
import sqlite3
import threading
from contextlib import closing, contextmanager

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from mycodo.config import SQLITE_BUSY_TIMEOUT

logger = logging.getLogger(__name__)

# session_scope() engines, one per database URL
_engines = {}
_engines_lock = threading.Lock()


def sqlite_path(db_uri):
    """The file of a SQLite database URL, or None for other databases and in-memory SQLite."""
    try:
        url = make_url(db_uri)
    except Exception:
        return None
    if url.get_backend_name() != 'sqlite' or url.database in (None, '', ':memory:'):
        return None
    return url.database


def get_engine(engine_url):
    """
    The engine for a database URL, created once per process. Each session still opens its own
    connection (NullPool), as when every session_scope() call created an engine.
    """
    with _engines_lock:
        engine = _engines.get(engine_url)
        if engine is None:
            connect_args = {'timeout': SQLITE_BUSY_TIMEOUT} if sqlite_path(engine_url) else {}
            engine = create_engine(engine_url, poolclass=NullPool, connect_args=connect_args)
            _engines[engine_url] = engine
        return engine


@contextmanager
def session_scope(db_uri):
    """Provide a transactional scope around a series of operations."""

    # configure Session class with desired options
    Session = sessionmaker()

    # later, we create the engine
    try:
        # Custom URI
        from mycodo.config_override import SQLALCHEMY_DATABASE_URI
        engine_url = SQLALCHEMY_DATABASE_URI
    except:
        # SQLite3
        engine_url = f"{db_uri}?check_same_thread=False"

    engine = get_engine(engine_url)

    # associate it with our custom Session class
    Session.configure(bind=engine)

    session = Session()
    try:
        yield session
        session.commit()
    except Exception as e:
        logger.exception("Error raised in session_scope.  Session will be rolled back: "
                         "db_uri='{uri}', error='{err}'".format(uri=db_uri, err=e))
        session.rollback()
        raise
    finally:
        session.close()


def enable_wal(db_uri):
    """
    Put a SQLite database in write-ahead log (WAL) mode: reads don't wait for writes, and a
    write only waits for another write, so the frontend and daemon no longer lock each other
    out. The mode is stored in the database file; the frontend and daemon set it when they start.
    """
    path = sqlite_path(db_uri)
    if not path or not os.path.isfile(path):
        return
    try:
        with closing(sqlite3.connect(path, timeout=SQLITE_BUSY_TIMEOUT)) as conn:
            mode = conn.execute('PRAGMA journal_mode=WAL').fetchone()[0]
        if mode != 'wal':
            logger.warning(f"The database {path} uses journal mode '{mode}', not WAL")
    except sqlite3.Error as err:
        logger.warning(f"Could not turn on WAL mode for the database {path}: {err}")


def copy_database(source, destination):
    """
    Copy a SQLite database that may be in use, with SQLite's backup function. The copy is
    consistent and includes changes still in the WAL file, which copying the database file
    alone would miss. The copy is a single file (rollback journal mode).
    """
    if not os.path.isfile(source):
        raise FileNotFoundError(f"Database not found: {source}")
    with closing(sqlite3.connect(source, timeout=SQLITE_BUSY_TIMEOUT)) as src, \
            closing(sqlite3.connect(destination)) as dest:
        src.backup(dest)
        dest.execute('PRAGMA journal_mode=DELETE')


def replace_database(source, destination):
    """
    Replace the contents of a SQLite database that may be in use with those of another
    database, with SQLite's backup function. Open connections, including their WAL file,
    stay consistent, which moving files into place would break. A database in WAL mode
    can't take another page size, so the source is converted to the destination's first.
    The source is changed only if its page size differs.
    """
    if not os.path.isfile(source):
        raise FileNotFoundError(f"Database not found: {source}")
    with closing(sqlite3.connect(source)) as src, \
            closing(sqlite3.connect(destination, timeout=SQLITE_BUSY_TIMEOUT)) as dest:
        page_size = dest.execute('PRAGMA page_size').fetchone()[0]
        if src.execute('PRAGMA page_size').fetchone()[0] != page_size:
            src.execute('PRAGMA journal_mode=DELETE')
            src.execute(f'PRAGMA page_size={int(page_size)}')
            src.execute('VACUUM')
        src.backup(dest)
