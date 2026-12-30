"""Creating the settings database and bringing it up to this version of Mycodo (Alembic).

The migrations are in the migrations folder next to this file, a new chain that starts at
Mycodo 9.0. There is no downgrade: Mycodo copies the database before an upgrade and a
rollback restores the copy.
"""

import contextlib
import os
import re
import sqlite3
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection
from sqlalchemy.orm import Session

from mycodo.db.defaults import ensure_defaults
from mycodo.db.engine import Database

MIGRATIONS = Path(__file__).parent / "migrations"


class MigrationError(Exception):
    """The database couldn't be brought up to date. Nothing was changed."""


def _config(connection: Connection | None = None) -> Config:
    config = Config()
    # Config reads % as the start of a placeholder
    config.set_main_option("script_location", str(MIGRATIONS).replace("%", "%%"))
    config.attributes["connection"] = connection
    return config


def head_revision() -> str:
    """The revision this version of Mycodo needs."""
    head = ScriptDirectory.from_config(_config()).get_current_head()
    if head is None:
        raise MigrationError("No migrations found")
    return head


def current_revision(database: Database) -> str | None:
    """The database's revision, or None for a new, empty database."""
    with database.engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def _unknown_revision(revision: str) -> str:
    # Mycodo 8's revisions are 12 hexadecimal characters; Mycodo 9's are numbers (0001)
    if re.fullmatch("[0-9a-f]{12}", revision):
        return (
            f"This is a Mycodo 8 database (revision {revision}). Mycodo 9 can't open it: "
            "its settings database is new, not an upgrade of Mycodo 8's"
        )
    return f"The database is from a newer version of Mycodo (revision {revision}) than this one"


def _set_foreign_keys(connection: Connection, on: bool) -> None:
    # On the driver's connection: SQLite only accepts this outside a transaction, and any
    # statement run through SQLAlchemy would begin one
    dbapi_connection = connection.connection.dbapi_connection
    assert dbapi_connection is not None
    cursor = dbapi_connection.cursor()
    cursor.execute(f"PRAGMA foreign_keys = {'ON' if on else 'OFF'}")
    cursor.close()


def copy_to(database: Database, copy: Path) -> None:
    """Copy the database, with what's still in its write-ahead log, to a file that isn't there yet.

    The file has its name once it's whole: a copy that was cut off isn't taken for one.
    """
    if copy.exists():
        raise MigrationError(f"{copy} is there already, and isn't written over")
    unfinished = copy.with_name(copy.name + ".unfinished")
    unfinished.unlink(missing_ok=True)
    # It has everything the database has, passwords too: nobody reads it who can't read that
    try:
        unfinished.touch(mode=0o600)
        with (
            contextlib.closing(sqlite3.connect(database.path)) as source,
            contextlib.closing(sqlite3.connect(unfinished)) as target,
        ):
            source.backup(target)
        unfinished.replace(copy)
        _to_disk(copy.parent)
    except BaseException:
        # A full disk, for one: what there is of it would only take up more
        unfinished.unlink(missing_ok=True)
        raise


def _to_disk(folder: Path) -> None:
    """Have a folder's list of files written: after a power cut, a file that was renamed has its new name."""
    if not hasattr(os, "O_DIRECTORY"):
        return
    opened = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(opened)
    finally:
        os.close(opened)


def changed_since(database: Path, copy: Path) -> bool:
    """Whether a newer version of Mycodo changed the settings since a copy of them was made, so the version the
    copy is from can't use them any more: the tables, or a device's options for a newer version of its module."""

    def look(file: Path) -> tuple[str | None, dict[str, tuple[str, int]]]:
        # A copy that's whole in one file is read as something nobody changes. Otherwise SQLite would make its two
        # helper files beside it, and leave them there.
        alone = file == copy and not file.with_name(file.name + "-wal").exists()
        how = "mode=ro&immutable=1" if alone else "mode=ro"
        with contextlib.closing(sqlite3.connect(f"{file.resolve().as_uri()}?{how}", uri=True)) as opened:
            revision = opened.execute("SELECT version_num FROM alembic_version").fetchone()
            devices = opened.execute("SELECT id, module, module_options_version FROM device").fetchall()
        return revision and revision[0], {one: (module, version) for one, module, version in devices}

    (now, devices), (then, before) = look(database), look(copy)
    return now != then or any(
        one in before and before[one][0] == module and version > before[one][1]
        for one, (module, version) in devices.items()
    )


def upgrade(database: Database, revision: str = "head") -> None:
    """Create the tables of a new database, or change an older one to this version's.

    All of it happens in one transaction, with the write lock held, so it's all or nothing and
    two processes can't do it at once. Foreign keys are off while it runs, as SQLite needs for
    a migration that rebuilds a table (dropping the old table would otherwise delete or refuse
    the rows that point to it), and checked before the changes are saved.

    The rows every database needs (the built-in roles) are added or brought up to date in the
    same transaction.
    """
    known = {script.revision for script in ScriptDirectory.from_config(_config()).walk_revisions()}
    with database.write_engine.connect() as connection:
        _set_foreign_keys(connection, False)
        try:
            with connection.begin():
                current = MigrationContext.configure(connection).get_current_revision()
                if current is not None and current not in known:
                    raise MigrationError(_unknown_revision(current))
                command.upgrade(_config(connection), revision)
                if revision == "head":
                    # The session works inside this transaction: its commit doesn't end it
                    with Session(bind=connection) as session:
                        ensure_defaults(session)
                        session.commit()
                broken = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
                if broken:
                    tables = ", ".join(sorted({row[0] for row in broken}))
                    raise MigrationError(f"The migration left rows that point to missing rows in: {tables}")
        finally:
            _set_foreign_keys(connection, True)
