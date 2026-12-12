# coding=utf-8
"""
Tests for mycodo/scripts/deploy_docs.py: the pages at the main address of the docs site
that redirect the old manual's addresses to the 8.x manual's folder.
"""
import importlib.util
import os
import subprocess
import sys

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
SCRIPT = os.path.join(REPO, 'mycodo', 'scripts', 'deploy_docs.py')

spec = importlib.util.spec_from_file_location('deploy_docs', SCRIPT)
deploy_docs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy_docs)

BASE_URL = 'https://kizniche.github.io/Mycodo/'


def write(path, text='page'):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def make_site(site):
    """The old manual at the main address, the 8.x manual in /8/ and a manual in /9/."""
    for page in ('Error-Codes/index.html', 'Inputs/index.html', 'Translations/index.html',
                 'mycodo-api.html', 'index.html', '404.html', 'assets/main.css',
                 'search/search_index.json', 'sitemap.xml', 'requirements.txt', 'images/old.png'):
        write(os.path.join(site, page), 'old')
    for page in ('index.html', '404.html', 'Error-Codes/index.html', 'Inputs/index.html',
                 'Methods/index.html', 'mycodo-api.html', 'images/new.png', 'install'):
        write(os.path.join(site, '8', page), 'manual 8')
    write(os.path.join(site, '9', 'Error-Codes', 'index.html'), 'manual 9')


def test_pages_lists_page_folders_and_files(tmp_path):
    for name in ('index.html', '404.html', 'mycodo-api.html', 'Inputs/index.html', 'Notes/old.html',
                 'assets/main.css', 'install'):
        write(os.path.join(str(tmp_path), name))

    assert sorted(deploy_docs.pages(str(tmp_path))) == ['Inputs/', 'Notes/old.html', 'mycodo-api.html']


def test_old_pages_redirect_to_the_same_page_in_the_version_folder(tmp_path):
    site = str(tmp_path)
    make_site(site)

    written = deploy_docs.write_root_redirects(site, '8', BASE_URL, {'8', '9'})

    page = read(os.path.join(site, 'Error-Codes', 'index.html'))
    assert 'location.replace("../8/Error-Codes/" + location.hash)' in page
    assert '<link rel="canonical" href="https://kizniche.github.io/Mycodo/8/Error-Codes/">' in page
    assert 'url=../8/Error-Codes/' in page
    assert 'location.replace("8/mycodo-api.html" + location.hash)' in read(os.path.join(site, 'mycodo-api.html'))
    # A page that's only in the 8.x manual gets a redirect too
    assert '"../8/Methods/"' in read(os.path.join(site, 'Methods', 'index.html'))
    # A page the 8.x manual no longer has opens its home page
    assert 'location.replace("../8/" + location.hash)' in read(os.path.join(site, 'Translations', 'index.html'))
    assert sorted(written) == ['Error-Codes/', 'Inputs/', 'Methods/', 'Translations/', 'mycodo-api.html']


def test_versions_home_and_404_are_left_alone(tmp_path):
    site = str(tmp_path)
    make_site(site)

    deploy_docs.write_root_redirects(site, '8', BASE_URL, {'8', '9'})

    assert read(os.path.join(site, '8', 'Error-Codes', 'index.html')) == 'manual 8'
    assert read(os.path.join(site, '9', 'Error-Codes', 'index.html')) == 'manual 9'
    # mike writes the main address's home page, and the default version its 404 page
    assert read(os.path.join(site, 'index.html')) == 'old'
    assert read(os.path.join(site, '404.html')) == 'old'


def test_old_files_are_removed_and_images_copied(tmp_path):
    site = str(tmp_path)
    make_site(site)

    deploy_docs.write_root_redirects(site, '8', BASE_URL, {'8', '9'})

    for name in ('assets', 'search', 'sitemap.xml', 'requirements.txt'):
        assert not os.path.exists(os.path.join(site, name)), name
    assert os.listdir(os.path.join(site, 'images')) == ['new.png']


def test_root_files_come_from_the_default_version(tmp_path):
    site = str(tmp_path)
    make_site(site)

    deploy_docs.write_root_files(site, '8')

    assert read(os.path.join(site, 'install')) == 'manual 8'
    assert read(os.path.join(site, '404.html')) == 'manual 8'
    assert os.path.exists(os.path.join(site, '.nojekyll'))


def test_a_version_only_goes_in_its_own_folder():
    """A branch's manual can't be published into another major version's folder."""
    major = deploy_docs.mycodo_major_version()
    other = str(int(major) + 1)

    result = subprocess.run([sys.executable, SCRIPT, other], capture_output=True, text=True)

    assert result.returncode != 0
    assert f'its manual belongs in /{major}/, not /{other}/' in result.stderr
