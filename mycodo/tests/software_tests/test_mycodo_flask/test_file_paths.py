# coding=utf-8
"""Files named in a form (module deletes, note attachments) stay inside their directory."""
import os
from unittest.mock import MagicMock

import mock
import pytest

from mycodo.databases.models import Notes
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
