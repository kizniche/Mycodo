# coding=utf-8
"""Tests for the version shown in the web interface."""
from mycodo.config import MYCODO_VERSION, UPGRADE_BRANCH
from mycodo.mycodo_flask.routes_static import version_display

COMMIT = "e7f0a921b75dbfd24f32d557994eb1ae08e66b19"


def show(path):
    return version_display.__wrapped__(str(path))


def test_release_install(tmp_path):
    assert show(tmp_path) == MYCODO_VERSION


def test_development_version_with_commit(tmp_path):
    (tmp_path / ".master").write_text(COMMIT + "\n")
    assert show(tmp_path) == f"{MYCODO_VERSION} ({UPGRADE_BRANCH} e7f0a92)"


def test_development_version_without_commit(tmp_path):
    (tmp_path / ".master").write_text("")
    assert show(tmp_path) == f"{MYCODO_VERSION} ({UPGRADE_BRANCH})"


def test_development_version_with_unexpected_content(tmp_path):
    (tmp_path / ".master").write_text("<script>")
    assert show(tmp_path) == f"{MYCODO_VERSION} ({UPGRADE_BRANCH})"
