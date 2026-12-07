# coding=utf-8
"""Tests for Settings > General, the brand and page title, and new admin users."""
import os
import re

import mock
import pytest

from mycodo.config import INSTALL_DIRECTORY
from mycodo.databases.models import Misc, User
from mycodo.tests.software_tests.conftest import login_user


@pytest.fixture()
def admin(testapp):
    with mock.patch('mycodo.mycodo_flask.routes_authentication.login_log'):
        login_user(testapp, 'admin', '53CR3t_p4zZW0rD')
    return testapp


@pytest.mark.parametrize('brand,title', [(None, None), ('', ''), ('hostname', 'hostname')])
def test_brand_and_title_show_the_hostname_when_not_set(admin, brand, title):
    misc = Misc.query.first()
    misc.brand_display = brand
    misc.title_display = title
    misc.save()

    page = admin.get('/live').text
    brand_text = re.search(r'id="daemon-status"[^>]*>(.*?)</a>', page, re.S).group(1)
    title_text = re.search(r'<title>(.*?)</title>', page, re.S).group(1)
    assert ' - ' in brand_text and 'time-update' in brand_text
    assert not title_text.startswith(' - ') and not title_text.startswith('Live')


def test_new_admin_gets_a_theme_that_exists(testapp):
    for each_admin in User.query.filter_by(role_id=1).all():
        each_admin.delete()
    # Skip the install notice, so the page shows the admin form
    misc = Misc.query.first()
    misc.dismiss_notification = 1
    misc.save()

    form = testapp.get('/create_admin').maybe_follow().forms['create_admin_form']
    form['username'] = 'newadmin'
    form['email'] = 'newadmin@example.com'
    form['password'] = 'Pa55word123'
    form['password_repeat'] = 'Pa55word123'
    form.submit()

    theme = User.query.filter_by(name='newadmin').first().theme
    assert theme.startswith('/static/css/')
    assert os.path.isfile(os.path.join(INSTALL_DIRECTORY, 'mycodo', 'mycodo_flask', theme.lstrip('/')))


def general_settings_fields(admin):
    """The Settings > General form's fields, as the page would submit them."""
    form = next(f for f in admin.get('/settings/general').forms.values()
                if f.action == '/settings/general')
    return dict((name, value) for name, value in form.submit_fields() if name)


def test_general_settings_page_shows_empty_custom_layout_not_none(admin):
    misc = Misc.query.first()
    misc.custom_css = None
    misc.custom_layout = None
    misc.save()

    page = admin.get('/settings/general').text
    assert 'name="custom_css" title="Set custom CSS" rows="4"></textarea>' in page
    assert 'name="custom_layout" title="Set custom Layout HTML" rows="4"></textarea>' in page


def test_partial_general_settings_save_keeps_brand_and_layout(admin):
    """A save without these fields doesn't set them to NULL (which hid the brand)."""
    fields = general_settings_fields(admin)
    for name in ('brand_display', 'title_display', 'custom_css', 'custom_layout', 'hostname_override'):
        fields.pop(name, None)

    with mock.patch('mycodo.mycodo_flask.utils.utils_settings.update_layout') as update_layout:
        admin.post('/settings/general', fields)

    misc = Misc.query.first()
    assert misc.brand_display == 'hostname'
    assert misc.title_display == 'hostname'
    assert misc.custom_css == ''
    assert misc.custom_layout == ''
    assert misc.hostname_override == ''
    update_layout.assert_not_called()


def test_custom_layout_of_none_uses_the_default_layout(tmp_path):
    from mycodo.utils import layouts
    default = tmp_path / "layout_default.html"
    default.write_text("default layout")
    layout = tmp_path / "layout.html"
    with mock.patch.object(layouts, 'PATH_TEMPLATE_LAYOUT', str(layout)), \
            mock.patch.object(layouts, 'PATH_TEMPLATE_LAYOUT_DEFAULT', str(default)):
        layouts.update_layout("None")
    assert layout.read_text() == "default layout"
