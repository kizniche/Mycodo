"""What every table of the settings database shares: the base class, IDs and times."""

import itertools
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime

from sqlalchemy import DateTime, MetaData
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.types import TypeDecorator

# Every constraint and index gets a predictable name, so a later migration can change it
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

ID_LENGTH = 36


def new_id() -> str:
    """A new row's ID: a UUID, the one ID used in URLs, the API, references and InfluxDB tags."""
    made = _made_by.get()
    return made() if made is not None else str(uuid.uuid4())


_made_by: ContextVar[Callable[[], str] | None] = ContextVar("made_by", default=None)


@contextmanager
def ids_from(seed: uuid.UUID) -> Iterator[None]:
    """New IDs follow from this one, in their order: rows that are made a second time in the same way, after the
    first time was taken back, have the same IDs."""
    numbers = itertools.count()
    before = _made_by.set(lambda: str(uuid.uuid5(seed, str(next(numbers)))))
    try:
        yield
    finally:
        _made_by.reset(before)


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """A time stored in UTC.

    SQLite keeps no time zone, so a time is converted to UTC when stored and comes back as UTC.
    A time without a time zone is refused: it would be stored as whatever the caller meant.
    """

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("A time needs a time zone to be stored (use UTC)")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
