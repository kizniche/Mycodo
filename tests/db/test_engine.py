"""Opening the settings database: what every connection is set to, and how sessions save."""

import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from mycodo.db import Database, Device
from mycodo.db.base import ids_from, new_id


def test_connections_enforce_foreign_keys_use_wal_and_wait_for_writes(database):
    with database.read() as session:
        assert session.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert session.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert session.execute(text("PRAGMA busy_timeout")).scalar() == 10000


def test_write_saves_when_the_block_ends(database, add_input):
    with database.write() as session:
        device_id = add_input(session).id
    with database.read() as session:
        assert session.get(Device, device_id).name == "Chamber climate"


def test_write_saves_nothing_when_it_raises(database, add_input):
    with pytest.raises(RuntimeError), database.write() as session:
        add_input(session)
        raise RuntimeError("something went wrong after the device was added")
    with database.read() as session:
        assert session.scalars(select(Device)).all() == []


def test_a_read_cant_change_anything(database, add_input):
    with database.write() as session:
        device_id = add_input(session).id
    with pytest.raises(OperationalError, match="readonly"), database.read() as session:
        add_input(session, name="Added while reading")
    with pytest.raises(OperationalError, match="readonly"), database.read() as session:
        session.get(Device, device_id).name = "Renamed while reading"
        session.commit()
    with pytest.raises(OperationalError, match="readonly"), database.read() as session:
        session.execute(text("DELETE FROM device"))
    with database.read() as session:
        assert [device.name for device in session.scalars(select(Device))] == ["Chamber climate"]


def test_what_was_to_be_written_isnt_in_an_error(database):
    with pytest.raises(OperationalError) as error, database.write() as session:
        session.execute(text("INSERT INTO nothing VALUES (:place)"), {"place": "51.4779"})
    assert "nothing" in str(error.value) and "51.4779" not in str(error.value)


def test_a_write_works_on_a_connection_a_read_used(database, add_input):
    # Connections are shared: the one a read just gave back is the one the next write gets
    for name in ("first", "second"):
        with database.read() as session:
            session.scalars(select(Device)).all()
        with database.write() as session:
            add_input(session, name=name)
    with database.read() as session:
        assert len(session.scalars(select(Device)).all()) == 2


def test_a_write_holds_the_write_lock_from_its_start_and_reading_goes_on(database, add_input):
    # A second process: its own connections to the same file, and little patience
    other = Database(database.path, busy_timeout=0.1)
    try:
        with database.write() as session:
            # Nothing was run in this write yet, and it already keeps other writes out
            with pytest.raises(OperationalError, match="database is locked"), other.write():
                pass
            add_input(session)
            # Reading isn't held up, and sees the database as it was before this write
            with other.read() as other_session:
                assert other_session.scalars(select(Device)).all() == []
        with other.write() as other_session:
            assert len(other_session.scalars(select(Device)).all()) == 1
    finally:
        other.close()


def names(database):
    with database.read() as session:
        return sorted(session.scalars(select(Device.name)))


def add(database, name, problem=None):
    with database.write() as session:
        session.add(Device(kind="input", module="any", name=name))
        session.flush()
        if problem:
            raise problem


def test_several_writes_together_are_saved_together(database):
    with database.together():
        assert database.is_together
        add(database, "one")
        # Read by a service that knows nothing of it
        assert names(database) == ["one"]
        add(database, "two")
    assert not database.is_together and names(database) == ["one", "two"]
    with pytest.raises(ValueError, match="no"), database.together():
        add(database, "three")
        raise ValueError("no")
    assert not database.is_together and names(database) == ["one", "two"]


def test_one_of_them_that_fails_takes_only_itself_back(database):
    with database.together():
        add(database, "one")
        with pytest.raises(ValueError, match="no"):
            add(database, "two", ValueError("no"))
        add(database, "three")
    assert names(database) == ["one", "three"]


def test_ids_that_are_the_same_the_second_time(database):
    seed = uuid.uuid4()
    with ids_from(seed):
        first = [new_id(), new_id()]
    with ids_from(seed):
        assert [new_id(), new_id()] == first
    assert len({*first, new_id(), new_id()}) == 4
