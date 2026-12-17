# coding=utf-8
"""Tests for the camera image routes and the time-lapse video command."""
import json
import os
from types import SimpleNamespace

import flask_login
import mock
import pytest

from mycodo.databases.models import CustomController, User
from mycodo.mycodo_flask.utils import utils_camera
from mycodo.widgets import widget_camera
from mycodo.tests.software_tests.conftest import login_user
from mycodo.utils.utils import random_alphanumeric

PASSWORD = '53CR3t_p4zZW0rD'


@pytest.fixture()
def camera(testapp, tmp_path):
    """A camera Function with one still image, and files outside its folder."""
    function = CustomController(device='camera_rpicam', name='Test Camera',
                                custom_options=json.dumps({}))
    function.save()

    still = tmp_path / "cameras" / function.unique_id / "still"
    still.mkdir(parents=True)
    (still / "Still-1.jpg").write_bytes(b"still image")
    (tmp_path / "cameras" / "outside.jpg").write_bytes(b"outside image")
    try:
        os.symlink(tmp_path / "cameras" / "outside.jpg", still / "link.jpg")
    except (OSError, NotImplementedError):
        pass

    with mock.patch('mycodo.mycodo_flask.routes_general.PATH_CAMERAS', str(tmp_path / "cameras")):
        yield function


@pytest.fixture()
def tmp_files(camera):
    """The camera's temporary image in /tmp, and another file in /tmp."""
    camera_tmp = f'/tmp/{camera.unique_id}_tmp.jpg'
    other_tmp = f'/tmp/mycodo-test-{random_alphanumeric(8)}.jpg'
    for path, content in ((camera_tmp, b"temporary image"), (other_tmp, b"other file")):
        with open(path, 'wb') as f:
            f.write(content)
    yield camera_tmp, other_tmp
    for path in (camera_tmp, other_tmp):
        os.remove(path)


@mock.patch('mycodo.mycodo_flask.routes_authentication.login_log')
def test_image_in_camera_folder_is_served(_, testapp, camera):
    login_user(testapp, 'admin', PASSWORD)
    response = testapp.get(f'/camera/{camera.unique_id}/still/Still-1.jpg')
    assert response.body == b"still image"


@mock.patch('mycodo.mycodo_flask.routes_authentication.login_log')
def test_files_outside_camera_folder_are_not_served(_, testapp, camera):
    login_user(testapp, 'admin', PASSWORD)
    for filename in ('..%2Foutside.jpg', 'link.jpg', 'missing.jpg'):
        response = testapp.get(f'/camera/{camera.unique_id}/still/{filename}', expect_errors=True)
        assert b"outside image" not in response.body
        assert response.text == "Image not found" or response.status_code == 404


@mock.patch('mycodo.mycodo_flask.routes_authentication.login_log')
def test_only_the_camera_temporary_image_is_served_from_tmp(_, testapp, camera, tmp_files):
    camera_tmp, other_tmp = tmp_files
    login_user(testapp, 'admin', PASSWORD)

    response = testapp.get(f'/camera/{camera.unique_id}/still/{os.path.basename(camera_tmp)}')
    assert response.body == b"temporary image"

    response = testapp.get(f'/camera/{camera.unique_id}/still/{os.path.basename(other_tmp)}')
    assert response.text == "Image not found"


@mock.patch('mycodo.mycodo_flask.routes_authentication.login_log')
def test_videos_are_downloads(_, testapp, camera, tmp_path):
    """Any file in the video folder, default or custom, is sent as a download."""
    video = tmp_path / "cameras" / camera.unique_id / "video"
    custom = tmp_path / "custom_video"
    for folder in (video, custom):
        folder.mkdir(parents=True)
        (folder / "Video-1.mp4").write_bytes(b"video")
        (folder / "page.html").write_bytes(b"<script>page</script>")
    login_user(testapp, 'admin', PASSWORD)

    for custom_path in ('', str(custom)):
        camera.custom_options = json.dumps({'custom_path_video': custom_path})
        camera.save()
        for filename, body in (('Video-1.mp4', b"video"), ('page.html', b"<script>page</script>")):
            response = testapp.get(f'/camera/{camera.unique_id}/video/{filename}')
            assert response.body == body
            disposition = response.headers['Content-Disposition']
            assert disposition.startswith('attachment;') and filename in disposition


@mock.patch('mycodo.mycodo_flask.routes_authentication.login_log')
def test_camera_image_needs_view_camera(_, testapp, camera):
    """The default Guest role can't view cameras."""
    login_user(testapp, 'guest', PASSWORD)

    response = testapp.get(f'/camera/{camera.unique_id}/still/Still-1.jpg', expect_errors=True)
    assert response.status_code == 403


def test_camera_widget_endpoints_need_view_camera(app, testapp, camera):
    """The Camera widget's endpoints (registered only when a dashboard has the widget)."""
    with app.test_request_context():
        flask_login.login_user(User.query.filter_by(name='guest').first())
        for response in (widget_camera.camera_img_acquire('new', camera.unique_id, 60),
                         widget_camera.camera_img_latest_timelapse(camera.unique_id, 60)):
            assert json.loads(response.get_data()) == ["Your permissions do not allow viewing cameras"]


def test_timelapse_video_command_is_not_run_in_a_shell(app, tmp_path):
    form = SimpleNamespace(
        camera_id=SimpleNamespace(data='camera-id'),
        timelapse_image_set=SimpleNamespace(data='Timelapse-set'),
        timelapse_fps=SimpleNamespace(data=30),
        timelapse_codec=SimpleNamespace(data='libx264; touch /tmp/x'))
    fake_camera = SimpleNamespace(unique_id='camera-id', path_timelapse=str(tmp_path))
    real_exists = os.path.exists

    with mock.patch.object(utils_camera, 'PATH_CAMERAS', str(tmp_path)), \
            mock.patch.object(utils_camera, 'assure_path_exists', side_effect=lambda p: p), \
            mock.patch.object(utils_camera, 'db_retrieve_table', return_value=fake_camera), \
            mock.patch.object(utils_camera.os.path, 'exists',
                              side_effect=lambda p: p == '/usr/bin/ffmpeg' or real_exists(p)), \
            mock.patch.object(utils_camera.subprocess, 'Popen') as popen:
        messages = utils_camera.camera_timelapse_video(form)

    assert not messages["error"]
    args, kwargs = popen.call_args
    command = args[0]
    assert isinstance(command, list)
    assert not kwargs.get('shell')
    assert command[command.index('-vcodec') + 1] == 'libx264; touch /tmp/x'
    assert command[command.index('-i') + 1] == f'{tmp_path}/Timelapse-set-%05d.jpg'
