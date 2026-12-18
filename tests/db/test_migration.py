"""Creating the database and bringing it up to date."""

import pytest
from sqlalchemy import inspect, text

from mycodo.db import Database, Role, current_revision, head_revision, migrate, upgrade
from mycodo.db.base import Base
from mycodo.db.migrate import MigrationError


def schema(database):
    """Every table and index as SQLite recorded it, by name."""
    with database.read() as session:
        rows = session.execute(
            text(
                "SELECT name, sql FROM sqlite_master "
                "WHERE name NOT LIKE 'sqlite_%' AND name NOT LIKE '%alembic_version%'"
            )
        )
        return {name: sql for name, sql in rows}


def test_a_new_database_gets_its_tables(new_database):
    assert current_revision(new_database) is None
    upgrade(new_database)
    assert current_revision(new_database) == head_revision()
    assert set(inspect(new_database.engine).get_table_names()) == {*Base.metadata.tables, "alembic_version"}


def test_the_migrations_create_exactly_what_the_models_declare(database, tmp_path):
    from_models = Database(tmp_path / "from_models.db")
    try:
        Base.metadata.create_all(from_models.write_engine)
        assert schema(database) == schema(from_models)
    finally:
        from_models.close()


def test_upgrading_an_up_to_date_database_changes_nothing(database):
    before = schema(database)
    upgrade(database)
    assert schema(database) == before
    assert current_revision(database) == head_revision()


def test_foreign_keys_are_enforced_again_after_an_upgrade(database):
    with database.engine.connect() as connection:
        assert connection.execute(text("PRAGMA foreign_keys")).scalar() == 1


def test_a_migration_that_fails_changes_nothing(new_database, monkeypatch):
    run_the_migrations = migrate.command.upgrade

    def failing_upgrade(config, revision):
        run_the_migrations(config, revision)
        assert "device" in inspect(config.attributes["connection"]).get_table_names()
        raise RuntimeError("the migration failed after creating the tables")

    monkeypatch.setattr(migrate.command, "upgrade", failing_upgrade)
    with pytest.raises(RuntimeError):
        upgrade(new_database)
    assert inspect(new_database.engine).get_table_names() == []
    assert current_revision(new_database) is None
    with new_database.engine.connect() as connection:
        assert connection.execute(text("PRAGMA foreign_keys")).scalar() == 1
    monkeypatch.undo()
    upgrade(new_database)
    assert current_revision(new_database) == head_revision()


def test_the_built_in_roles_are_saved_with_the_tables_or_not_at_all(new_database, monkeypatch):
    def failing_defaults(session):
        session.add(Role(name="Admin", key="admin"))
        session.flush()
        raise RuntimeError("adding the built-in roles failed")

    monkeypatch.setattr(migrate, "ensure_defaults", failing_defaults)
    with pytest.raises(RuntimeError):
        upgrade(new_database)
    assert inspect(new_database.engine).get_table_names() == []
    monkeypatch.undo()
    upgrade(new_database)
    with new_database.read() as session:
        assert session.execute(text("SELECT count(*) FROM role")).scalar() == 5
        assert session.execute(text("PRAGMA foreign_keys")).scalar() == 1


def test_a_database_in_a_folder_with_an_odd_name_opens(tmp_path):
    folder = tmp_path / "my data #1 (50%)"
    folder.mkdir()
    database = Database(folder / "mycodo.db")
    try:
        upgrade(database)
        assert (folder / "mycodo.db").exists()
    finally:
        database.close()


def test_a_migration_that_leaves_broken_links_is_refused(database, monkeypatch):
    def breaking_upgrade(config, revision):
        # Foreign keys are off during a migration, so this goes through until the check at the end
        config.attributes["connection"].execute(
            text("INSERT INTO channel (id, device_id, number, name, options) VALUES ('c', 'no device', 0, '', '{}')")
        )

    monkeypatch.setattr(migrate.command, "upgrade", breaking_upgrade)
    with pytest.raises(MigrationError, match="channel"):
        upgrade(database)
    with database.read() as session:
        assert session.execute(text("SELECT count(*) FROM channel")).scalar() == 0


def test_a_database_from_a_newer_mycodo_is_refused(database):
    with database.write() as session:
        session.execute(text("UPDATE alembic_version SET version_num = '9999'"))
    with pytest.raises(MigrationError, match="newer version of Mycodo"):
        upgrade(database)


def test_a_mycodo_8_database_is_refused_and_named(new_database):
    # What a Mycodo 8 database has: its own revision and tables
    with new_database.write() as session:
        session.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        session.execute(text("INSERT INTO alembic_version VALUES ('1976043ed2e5')"))
        session.execute(text("CREATE TABLE input (id INTEGER PRIMARY KEY, unique_id VARCHAR)"))
    with pytest.raises(MigrationError, match="Mycodo 8 database"):
        upgrade(new_database)
    assert set(inspect(new_database.engine).get_table_names()) == {"alembic_version", "input"}
