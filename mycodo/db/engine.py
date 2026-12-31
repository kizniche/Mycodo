"""Opening the settings database (SQLite).

The daemon and the web server each open the same file. Every connection has foreign keys
enforced (SQLite leaves them off unless asked), write-ahead logging so reading doesn't wait for
a write, and a time to wait for another process's write before giving up.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from sqlalchemy import URL, Connection, create_engine, event
from sqlalchemy.orm import Session

# Seconds to wait for another connection's write to finish
BUSY_TIMEOUT = 10.0

_WRITE = "mycodo_write"


class Database:
    """The settings database. A process opens it once and takes sessions from it.

    Use ``read()`` to look things up and ``write()`` to change them: a write takes the
    database's write lock when it starts, so it never fails halfway because another process
    changed something in between, and two writes wait for each other instead. The same goes
    for ``engine`` (reads only) and ``write_engine``.
    """

    def __init__(self, path: Path, busy_timeout: float = BUSY_TIMEOUT) -> None:
        self.path = path
        # The session that everything shares in this thread now, while together() lasts
        self._shared: ContextVar[Session | None] = ContextVar("shared", default=None)
        # What was to be written isn't in the text of an error: that's logged, and it can be a secret or a place
        self.engine = create_engine(URL.create("sqlite", database=str(path)), hide_parameters=True)
        # The same connections, with transactions that take the write lock when they begin
        self.write_engine = self.engine.execution_options(**{_WRITE: True})
        busy_timeout_ms = int(busy_timeout * 1000)

        @event.listens_for(self.engine, "connect")
        def on_connect(dbapi_connection: Any, _record: Any) -> None:
            # The sqlite3 module would begin transactions itself, late and never for reading.
            # Mycodo begins them (on_begin), so a transaction covers everything read and written in it.
            dbapi_connection.isolation_level = None
            cursor = dbapi_connection.cursor()
            cursor.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")
            cursor.execute("PRAGMA foreign_keys = ON")
            cursor.execute("PRAGMA journal_mode = WAL")
            cursor.close()

        @event.listens_for(self.engine, "begin")
        def on_begin(connection: Connection) -> None:
            write = connection.get_execution_options().get(_WRITE, False)
            # A read can't change anything, so nothing is ever written without the write lock
            connection.exec_driver_sql(f"PRAGMA query_only = {'OFF' if write else 'ON'}")
            connection.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")

    @contextmanager
    def read(self) -> Iterator[Session]:
        """A session for reading. The database refuses any change made in it."""
        if (shared := self._shared.get()) is not None:
            yield shared
            return
        with Session(self.engine) as session:
            yield session

    @contextmanager
    def write(self) -> Iterator[Session]:
        """A session for changing things, saved together when the block ends, or not at all if it raises."""
        if (shared := self._shared.get()) is not None:
            # What this block did is taken back if it raises, and the rest stays for whoever catches that
            with shared.begin_nested():
                yield shared
            return
        with Session(self.write_engine) as session, session.begin():
            # Take the write lock now, not at the first statement
            session.connection()
            yield session

    @contextmanager
    def together(self) -> Iterator[Session]:
        """One write for all that's read and written in the block, by whichever service: saved together when it ends,
        or not at all if it raises."""
        with self.write() as session:
            before = self._shared.set(session)
            try:
                yield session
            finally:
                self._shared.reset(before)

    @property
    def is_together(self) -> bool:
        return self._shared.get() is not None

    def close(self) -> None:
        self.engine.dispose()
