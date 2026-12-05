# coding=utf-8
"""Tests that the note attachment route only serves files inside the attachment directory."""
import os

import mock
import pytest
from webtest import TestApp


@pytest.fixture()
def attachment_dirs(tmp_path):
    """An attachment directory with one real file, plus a file and a sibling directory outside it."""
    attachments = tmp_path / "note_attachments"
    attachments.mkdir()
    (attachments / "notes.txt").write_text("attachment contents")

    outside = tmp_path / "outside.txt"
    outside.write_text("secret contents")

    # Shares the "note_attachments" name prefix, but is a different directory
    sibling = tmp_path / "note_attachments_other"
    sibling.mkdir()
    (sibling / "other.txt").write_text("sibling contents")

    return attachments, outside, sibling


@pytest.fixture()
def client(app, testapp):
    """Web test client with login checks turned off, so only the path check is tested."""
    app.config['LOGIN_DISABLED'] = True
    return TestApp(app)


def make_symlink(target, link):
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("Creating symlinks isn't supported here")


def test_attachment_is_served(client, attachment_dirs):
    attachments, _outside, _sibling = attachment_dirs

    with mock.patch('mycodo.mycodo_flask.routes_general.PATH_NOTE_ATTACHMENTS', str(attachments)):
        response = client.get('/note_attachment/notes.txt')

    assert response.status_code == 200
    assert b"attachment contents" in response.body


def test_symlink_to_outside_file_is_not_served(client, attachment_dirs):
    attachments, outside, _sibling = attachment_dirs
    make_symlink(outside, attachments / "link.txt")

    with mock.patch('mycodo.mycodo_flask.routes_general.PATH_NOTE_ATTACHMENTS', str(attachments)):
        response = client.get('/note_attachment/link.txt', expect_errors=True)

    assert response.status_code == 404
    assert b"secret contents" not in response.body


def test_symlink_to_sibling_directory_is_not_served(client, attachment_dirs):
    """A directory whose name starts with the attachment directory's name is still outside it."""
    attachments, _outside, sibling = attachment_dirs
    make_symlink(sibling / "other.txt", attachments / "sibling.txt")

    with mock.patch('mycodo.mycodo_flask.routes_general.PATH_NOTE_ATTACHMENTS', str(attachments)):
        response = client.get('/note_attachment/sibling.txt', expect_errors=True)

    assert response.status_code == 404
    assert b"sibling contents" not in response.body


def test_missing_attachment_returns_404(client, attachment_dirs):
    attachments, _outside, _sibling = attachment_dirs

    with mock.patch('mycodo.mycodo_flask.routes_general.PATH_NOTE_ATTACHMENTS', str(attachments)):
        response = client.get('/note_attachment/missing.txt', expect_errors=True)

    assert response.status_code == 404
