import pytest

from mycodo.db import Database, upgrade


@pytest.fixture
def new_database(tmp_path):
    """An empty settings database file, before any migration."""
    database = Database(tmp_path / "mycodo.db")
    yield database
    database.close()


@pytest.fixture
def database(new_database):
    """A settings database with its tables and built-in roles."""
    upgrade(new_database)
    return new_database
