# coding=utf-8
"""Files named in a form or an import (module deletes, note attachments) stay inside their directory."""
import csv
import io
import os
import zipfile
from unittest.mock import MagicMock

import mock
import pytest

from mycodo.databases.models import Notes, NoteTags
from mycodo.mycodo_flask.utils import utils_notes, utils_settings
from mycodo.mycodo_flask.utils.utils_general import path_in_directory
from mycodo.mycodo_flask.utils.utils_notes import attachment_name


def make_symlink(target, link):
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("Creating symlinks isn't supported here")


@pytest.fixture()
def folders(tmp_path):
    """A directory with a file, a file outside it, and a sibling directory sharing its name prefix."""
    inside = tmp_path / 'custom'
    inside.mkdir()
    (inside / 'module.py').write_text('inside')
    (tmp_path / 'outside.py').write_text('outside')
    (tmp_path / 'custom_other').mkdir()
    (tmp_path / 'custom_other' / 'other.py').write_text('sibling')
    return inside, tmp_path


def test_path_in_directory(folders):
    inside, tmp_path = folders
    real_inside = os.path.realpath(inside)

    assert path_in_directory(inside, 'module.py') == os.path.join(real_inside, 'module.py')
    assert path_in_directory(inside, os.path.join(inside, 'module.py')) == os.path.join(real_inside, 'module.py')
    assert path_in_directory(inside, '../outside.py') is None
    assert path_in_directory(inside, str(tmp_path / 'outside.py')) is None
    assert path_in_directory(inside, '../custom_other/other.py') is None
    assert path_in_directory(inside, '') is None
    assert path_in_directory(inside, '.') is None


def test_path_in_directory_refuses_a_link_out(folders):
    inside, tmp_path = folders
    make_symlink(tmp_path / 'outside.py', inside / 'link.py')

    assert path_in_directory(inside, 'link.py') is None


@pytest.mark.parametrize('name, expected', [
    ('photo.jpg', 'id_photo.jpg'),
    ('../../etc/passwd', 'id_passwd'),
    ('..\\..\\boot.ini', 'id_boot.ini'),
    ('/etc/hosts', 'id_hosts'),
    ('a,b.txt', 'id_a_b.txt'),
    ('', None),
    (None, None),
    ('folder/', None),
])
def test_attachment_name(name, expected):
    assert attachment_name('id', name) == expected


#
# Module deletes
#

DELETES = [
    ('settings_function_delete', 'controller_id', 'PATH_FUNCTIONS_CUSTOM'),
    ('settings_action_delete', 'action_id', 'PATH_ACTIONS_CUSTOM'),
    ('settings_output_delete', 'output_id', 'PATH_OUTPUTS_CUSTOM'),
    ('settings_widget_delete', 'widget_id', 'PATH_WIDGETS_CUSTOM'),
    ('settings_input_delete', 'input_id', 'PATH_INPUTS_CUSTOM'),
]


def delete_module(helper, field, path_name, directory, name):
    form = MagicMock()
    setattr(getattr(form, field), 'data', name)
    with mock.patch.object(utils_settings, path_name, str(directory)), \
            mock.patch.object(utils_settings.subprocess, 'Popen') as popen:
        getattr(utils_settings, helper)(form)
    return popen


@pytest.mark.parametrize('helper, field, path_name', DELETES, ids=[d[0] for d in DELETES])
def test_module_delete_stays_in_its_folder(testapp, folders, helper, field, path_name):
    inside, tmp_path = folders

    for name in ('../outside', str(tmp_path / 'outside'), '../custom_other/other'):
        popen = delete_module(helper, field, path_name, inside, name)
        popen.assert_not_called()  # No frontend reload, nothing deleted

    assert (tmp_path / 'outside.py').exists()
    assert (tmp_path / 'custom_other' / 'other.py').exists()

    popen = delete_module(helper, field, path_name, inside, 'MODULE')

    assert not (inside / 'module.py').exists()
    popen.assert_called_once()


def test_input_delete_keeps_built_in_modules(testapp, folders):
    """A built-in Input's name gives the path of its file in mycodo/inputs."""
    inside, _ = folders
    with mock.patch.object(utils_settings.os, 'remove') as remove:
        popen = delete_module('settings_input_delete', 'input_id', 'PATH_INPUTS_CUSTOM', inside, 'MYCODO_RAM')

    remove.assert_not_called()
    popen.assert_not_called()


#
# Note attachments
#

@pytest.fixture()
def note(testapp, tmp_path):
    """A note with one attachment, its attachment directory, and a file outside it."""
    attachments = tmp_path / 'note_attachments'
    attachments.mkdir()
    (tmp_path / 'outside.txt').write_text('outside')
    note = Notes(name='Note', note='text', tags='').save()
    note.files = f'{note.unique_id}_photo.jpg'
    note.save()
    (attachments / note.files).write_text('photo')
    with mock.patch.object(utils_notes, 'PATH_NOTE_ATTACHMENTS', str(attachments)):
        yield note, attachments, tmp_path


def note_form(note, file_selected, rename_name=None):
    form = MagicMock()
    form.note_unique_id.data = note.unique_id
    form.file_selected.data = file_selected
    form.rename_name.data = rename_name
    return form


def files_of(note):
    return Notes.query.filter(Notes.unique_id == note.unique_id).first().files


@pytest.mark.parametrize('name', ['../outside.txt', 'OUTSIDE'])
def test_attachment_delete_only_deletes_the_notes_files(note, name):
    note, attachments, tmp_path = note
    if name == 'OUTSIDE':
        name = str(tmp_path / 'outside.txt')

    utils_notes.file_del(note_form(note, name))

    assert (tmp_path / 'outside.txt').exists()
    assert files_of(note) == f'{note.unique_id}_photo.jpg'


def test_attachment_delete(note):
    note, attachments, _ = note

    utils_notes.file_del(note_form(note, f'{note.unique_id}_photo.jpg'))

    assert not (attachments / f'{note.unique_id}_photo.jpg').exists()
    assert files_of(note) == ''


def test_attachment_rename_keeps_the_file_in_the_folder(note):
    note, attachments, tmp_path = note

    utils_notes.file_rename(note_form(note, f'{note.unique_id}_photo.jpg', rename_name='../../moved.jpg'))

    assert (attachments / f'{note.unique_id}_moved.jpg').read_text() == 'photo'
    assert not (tmp_path / 'moved.jpg').exists()
    assert files_of(note) == f'{note.unique_id}_moved.jpg'


def test_attachment_rename_only_renames_the_notes_files(note):
    note, attachments, tmp_path = note

    utils_notes.file_rename(note_form(note, '../outside.txt', rename_name='taken.txt'))

    assert (tmp_path / 'outside.txt').exists()
    assert not (attachments / f'{note.unique_id}_taken.txt').exists()
    assert files_of(note) == f'{note.unique_id}_photo.jpg'


def test_note_delete_removes_only_its_own_attachments(note):
    note, attachments, tmp_path = note
    (attachments / 'other_photo.jpg').write_text('of another note')

    utils_notes.note_del(note_form(note, ''))

    assert sorted(p.name for p in attachments.iterdir()) == ['other_photo.jpg']
    assert (tmp_path / 'outside.txt').exists()
    assert Notes.query.count() == 0


@pytest.mark.parametrize('unique_id', ['../outside', '*', '../'])
def test_deleting_a_note_with_a_made_up_id_removes_no_files(note, unique_id):
    """Such a note can be in the database already, from an import before the ID was checked."""
    _, attachments, tmp_path = note
    bad = Notes(name='Bad', note='text', tags='', files='x', unique_id=unique_id).save()

    utils_notes.note_del(note_form(bad, ''))

    assert (tmp_path / 'outside.txt').exists()
    assert len(list(attachments.iterdir())) == 1
    assert Notes.query.filter(Notes.name == 'Bad').count() == 0


def exported(files_shown):
    """The notes export: the names in its ZIP file, and everything in it."""
    with mock.patch.object(utils_notes, 'notes_filter', return_value=([], files_shown)):
        _, data = utils_notes.export_notes(MagicMock())
    archive = zipfile.ZipFile(data)
    return archive.namelist(), b''.join(archive.read(name) for name in archive.namelist()), data


@pytest.fixture()
def tagged(note):
    """The note with a tag, which an export needs."""
    note, attachments, tmp_path = note
    note.tags = NoteTags(name='Tag').save().unique_id
    note.save()
    return note, attachments, tmp_path


@pytest.mark.parametrize('name', ['../outside.txt', 'OUTSIDE', 'gone.txt', 'nul\0name'])
def test_export_has_only_files_of_the_attachment_folder(tagged, name):
    note, _, tmp_path = tagged
    name = str(tmp_path / 'outside.txt') if name == 'OUTSIDE' else name
    note.files = f'{note.files},{name}'
    note.save()

    names, contents, _ = exported(Notes.query)

    assert [n for n in names if not n.endswith('.csv')] == [f'attachments/{note.unique_id}_photo.jpg']
    assert b'photo' in contents and b'outside' not in contents.replace(b'outside.txt', b'')


def import_archive(monkeypatch, tmp_path, data):
    """Import a notes export, and return what the page is told: the errors."""
    form = MagicMock()
    form.notes_import_file.data.filename = 'notes.zip'
    form.notes_import_file.data.save = lambda path: open(path, 'wb').write(data)
    monkeypatch.setattr(utils_notes, 'INSTALL_DIRECTORY', str(tmp_path / 'install'))
    monkeypatch.setattr(utils_notes, 'assure_path_exists', lambda path: os.makedirs(path, exist_ok=True))
    with mock.patch.object(utils_notes, 'flash_success_errors') as told:
        utils_notes.import_notes(form)
    return told.call_args.args[0]


@pytest.mark.parametrize('end', ['photo.jpg', 'a\\b.jpg'])
def test_an_export_can_be_imported_again(tagged, monkeypatch, end):
    """Also with a backslash in a name, which Mycodo kept before 8.20.2."""
    note, attachments, tmp_path = tagged
    unique_id, name = note.unique_id, f'{note.unique_id}_{end}'
    (attachments / note.files).rename(attachments / name)
    note.files = name
    note.save()
    _, _, data = exported(Notes.query)
    note.delete()
    (attachments / name).unlink()

    assert import_archive(monkeypatch, tmp_path, data.getvalue()) == []

    imported = Notes.query.filter(Notes.unique_id == unique_id).one()
    assert (imported.name, imported.files) == ('Note', name)
    assert (attachments / name).read_text() == 'photo'


def test_an_export_without_a_missing_file_can_be_imported(tagged, monkeypatch):
    """Before 8.20.2 a name could have a comma: the note lists it as two files, and neither exists."""
    note, attachments, tmp_path = tagged
    unique_id, photo = note.unique_id, note.files
    (attachments / f'{unique_id}_a, b.jpg').write_text('comma')
    note.files = f'{photo},{unique_id}_a, b.jpg'
    note.save()
    with mock.patch.object(utils_notes, 'flash') as told:
        _, _, data = exported(Notes.query)
    note.delete()
    (attachments / photo).unlink()

    assert "weren't found" in told.call_args.args[0]
    assert import_archive(monkeypatch, tmp_path, data.getvalue()) == []
    assert Notes.query.filter(Notes.unique_id == unique_id).one().files == photo
    assert (attachments / photo).read_text() == 'photo'


GOOD_ID = 'a4d2b1c8-1f3e-4d5a-9b6c-7d8e9f0a1b2c'


OTHER_ID = 'b4d2b1c8-1f3e-4d5a-9b6c-7d8e9f0a1b2c'
TIME = '2026-01-01 00:00:00'


@pytest.mark.parametrize('unique_id, time, tags, files', [
    ('../outside', TIME, 'id,Tag', 'x'),
    ('*', TIME, 'id,Tag', 'x'),
    ('', TIME, 'id,Tag', ''),
    (GOOD_ID, TIME, 'id,Tag', '../outside.txt'),
    (GOOD_ID, TIME, 'id,Tag', f'{GOOD_ID}_/../../outside.txt'),
    (GOOD_ID, TIME, 'id,Tag', '/etc/hostname'),
    (GOOD_ID, TIME, 'id,Tag', '..'),
    (GOOD_ID, TIME, 'id,Tag', f'{GOOD_ID}_photo.jpg,{OTHER_ID}_photo.jpg'),
    (GOOD_ID, 'yesterday', 'id,Tag', ''),
    (GOOD_ID, TIME, 'a tag without its name', ''),
])
def test_import_refuses_what_mycodo_never_makes(note, monkeypatch, unique_id, time, tags, files):
    """One bad note, and none of the file's notes are imported."""
    _, attachments, tmp_path = note
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow(['ID', 'UUID', 'Time', 'Name', 'Note', 'Tags', 'Files'])
    writer.writerow([1, OTHER_ID, TIME, 'Good', 'text', 'id,Tag', ''])
    writer.writerow([2, unique_id, time, 'Bad', 'text', tags, files])
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        archive.writestr('x_notes_exported.csv', text.getvalue())

    errors = import_archive(monkeypatch, tmp_path, data.getvalue())

    assert len(errors) == 1 and errors[0].startswith('Exception: ')
    assert [n.name for n in Notes.query.all()] == ['Note']
    assert len(list(attachments.iterdir())) == 1
