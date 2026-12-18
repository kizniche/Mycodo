"""Alembic's environment. mycodo.db.migrate runs it with a connection that's in a transaction."""

from alembic import context

from mycodo.db import models  # noqa: F401  (registers the tables with Base.metadata)
from mycodo.db.base import Base

context.configure(
    connection=context.config.attributes["connection"],
    target_metadata=Base.metadata,
    # SQLite's CREATE and ALTER are part of the transaction, so a failed migration changes nothing
    transactional_ddl=True,
    # SQLite can't alter most things in place: later migrations rebuild the table instead
    render_as_batch=True,
)

with context.begin_transaction():
    context.run_migrations()
