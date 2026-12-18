"""Notes, their files and their tags."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError

from mycodo.db import Note, NoteFile, Tag


def count(session, model):
    return session.scalar(select(func.count()).select_from(model))


@pytest.fixture
def notes(database):
    """Two notes that share a tag; the first has a file and a tag of its own."""
    with database.write() as session:
        harvest, flush = Tag(name="harvest"), Tag(name="first flush")
        first = Note(name="Picked 300 g", text="Caps fully open", tags=[harvest, flush])
        first.files.append(NoteFile(file_name="tray.jpg", stored_name="3f2a-tray.jpg"))
        second = Note(name="Picked 250 g", time=datetime(2026, 12, 1, 8, 0, tzinfo=UTC), tags=[harvest])
        session.add_all([first, second])
        session.flush()
        return {"first": first.id, "second": second.id, "harvest": harvest.id}


def test_a_notes_time_is_now_unless_given(database, notes):
    before = datetime.now(UTC)
    with database.read() as session:
        assert session.get(Note, notes["second"]).time == datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
        first = session.get(Note, notes["first"])
        assert (before - first.time).total_seconds() < 60
        assert (first.text, session.get(Note, notes["second"]).text) == ("Caps fully open", "")


def test_a_tag_is_shared_between_notes(database, notes):
    with database.read() as session:
        harvest = session.get(Tag, notes["harvest"])
        assert sorted(note.name for note in harvest.notes) == ["Picked 250 g", "Picked 300 g"]
        assert sorted(tag.name for tag in session.get(Note, notes["first"]).tags) == ["first flush", "harvest"]


def test_deleting_a_note_takes_its_files_and_tag_links_and_keeps_the_tags(database, notes):
    with database.write() as session:
        session.execute(delete(Note).where(Note.id == notes["first"]))
    with database.read() as session:
        assert (count(session, Note), count(session, NoteFile), count(session, Tag)) == (1, 0, 2)
        assert session.execute(text("SELECT count(*) FROM note_tag")).scalar() == 1


def test_deleting_a_tag_keeps_the_notes(database, notes):
    with database.write() as session:
        session.execute(delete(Tag).where(Tag.id == notes["harvest"]))
    with database.read() as session:
        assert count(session, Note) == 2
        assert [tag.name for tag in session.get(Note, notes["first"]).tags] == ["first flush"]
        assert session.get(Note, notes["second"]).tags == []


def test_removing_a_tag_from_a_note_keeps_the_tag(database, notes):
    with database.write() as session:
        session.get(Note, notes["second"]).tags = []
    with database.read() as session:
        assert count(session, Tag) == 2
        assert [note.name for note in session.get(Tag, notes["harvest"]).notes] == ["Picked 300 g"]


def test_tag_names_and_stored_file_names_are_used_once(database, notes):
    with pytest.raises(IntegrityError, match="UNIQUE"), database.write() as session:
        session.add(Tag(name="harvest"))
    with pytest.raises(IntegrityError, match="UNIQUE"), database.write() as session:
        session.add(NoteFile(note_id=notes["second"], file_name="another.jpg", stored_name="3f2a-tray.jpg"))
    # Two files can have been uploaded under the same name
    with database.write() as session:
        session.add(NoteFile(note_id=notes["second"], file_name="tray.jpg", stored_name="9c1d-tray.jpg"))
