"""
Publish this branch's manual into its own folder of the docs site (the gh-pages branch).

Each major version has a folder: https://kizniche.github.io/Mycodo/8/ for 8.x and /9/ for
Mycodo 9. The main page, https://kizniche.github.io/Mycodo/, opens the newest stable version
(--default). The 8.x manual used to be at the main address itself, so the old page addresses
(from older Mycodo versions, the forum and issues) get a page that redirects to the same page
in /8/, keeping the #section.

Run from the root of the branch being published, with the docs requirements installed:

    python tools/deploy_docs.py 9 --title 9.x --push

(On the 8.x branch this script is mycodo/scripts/deploy_docs.py.)

The "Deploy docs" workflow (.github/workflows/docs.yml) runs this. Without --push, the commits
stay on the local gh-pages branch, to look at before publishing.
"""
import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))

# The version whose manual was at the main address before each version got a folder
ROOT_VERSION = '8'

# Folders the old manual had at the main address that aren't pages. They hold images and
# files that other sites may link to, which a redirect page can't forward, so they're
# kept as a copy of the ROOT_VERSION manual's.
ROOT_COPIES = ('images', 'custom_pdf')

# Left over at the main address from the old manual and no longer used
ROOT_LEFTOVERS = ('assets', 'search', 'sitemap.xml', 'sitemap.xml.gz', 'requirements.txt')

REDIRECT_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Mycodo Manual</title>
<link rel="canonical" href="{url}">
<meta name="robots" content="noindex">
<script>location.replace({target_js} + location.hash)</script>
<noscript><meta http-equiv="refresh" content="0; url={target}"></noscript>
</head>
<body>
<p>This page moved to <a href="{target}">{url}</a></p>
</body>
</html>
"""


def run(*args, cwd=REPO_ROOT):
    """Run a command, stopping the script if it fails."""
    print('+ ' + ' '.join(args), flush=True)
    subprocess.run(args, cwd=cwd, check=True)


def mycodo_major_version():
    """The major version in mycodo/__init__.py, for example '9'."""
    with open(os.path.join(REPO_ROOT, 'mycodo', '__init__.py'), encoding='utf-8') as f:
        match = re.search(r'^__version__ = "(\d+)\.', f.read(), re.MULTILINE)
    return match.group(1) if match else None


def site_url():
    """site_url from mkdocs.yml, ending with a slash."""
    with open(os.path.join(REPO_ROOT, 'mkdocs.yml'), encoding='utf-8') as f:
        match = re.search(r'^site_url:\s*(\S+)', f.read(), re.MULTILINE)
    return match.group(1).rstrip('/') + '/'


def redirect_page(target, url):
    """A page that opens target (relative to the page), keeping the #section."""
    return REDIRECT_PAGE.format(target=html.escape(target), target_js=json.dumps(target), url=html.escape(url))


def pages(directory):
    """
    Page paths in a built manual, relative to it: 'Error-Codes/' for a page in a folder,
    'mycodo-api.html' for a file. Not the home page or the 404 page.
    """
    found = []
    for folder, sub_folders, files in os.walk(directory):
        sub_folders.sort()
        relative = os.path.relpath(folder, directory).replace(os.sep, '/')
        for name in sorted(files):
            if not name.endswith('.html'):
                continue
            if name == 'index.html':
                if relative != '.':
                    found.append(relative + '/')
            elif not (relative == '.' and name == '404.html'):
                found.append(name if relative == '.' else f'{relative}/{name}')
    return found


def write_root_redirects(site, version, base_url, versions):
    """
    At the main address, replace each page of the old manual with a page that redirects to
    the same page in the version's folder, and each old page that no longer exists with one
    that redirects to the version's home page. Version folders aren't touched.
    """
    version_dir = os.path.join(site, version)
    version_pages = {page for page in pages(version_dir) if page.split('/')[0] not in ROOT_COPIES}

    old_pages = set()
    for name in os.listdir(site):
        path = os.path.join(site, name)
        if name in versions or name in ROOT_COPIES or name in ROOT_LEFTOVERS:
            continue
        if os.path.isdir(path):
            old_pages.update(f'{name}/{page}' for page in pages(path))
            if os.path.exists(os.path.join(path, 'index.html')):
                old_pages.add(name + '/')
        elif name.endswith('.html') and name not in ('index.html', '404.html'):
            old_pages.add(name)

    for name in ROOT_LEFTOVERS:
        path = os.path.join(site, name)
        if os.path.isdir(path):
            shutil.rmtree(path)
        elif os.path.exists(path):
            os.remove(path)

    written = []
    for page in sorted(version_pages | old_pages):
        destination = page if page in version_pages else ''
        depth = page.rstrip('/').count('/') + (1 if page.endswith('/') else 0)
        target = '../' * depth + f'{version}/{destination}'
        if page.endswith('/'):
            file_path = os.path.join(site, *page.rstrip('/').split('/'), 'index.html')
        else:
            file_path = os.path.join(site, *page.split('/'))
        if os.path.isdir(file_path):
            shutil.rmtree(file_path)
        os.makedirs(os.path.dirname(file_path), exist_ok=True)
        with open(file_path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(redirect_page(target, f'{base_url}{version}/{destination}'))
        written.append(page)

    for name in ROOT_COPIES:
        source = os.path.join(version_dir, name)
        destination = os.path.join(site, name)
        if os.path.isdir(destination):
            shutil.rmtree(destination)
        if os.path.isdir(source):
            shutil.copytree(source, destination)
    return written


def write_root_files(site, version):
    """The main address's install script and 404 page come from the version it opens."""
    version_dir = os.path.join(site, version)
    for name in ('install', '404.html'):
        source = os.path.join(version_dir, name)
        if os.path.exists(source):
            shutil.copyfile(source, os.path.join(site, name))
    open(os.path.join(site, '.nojekyll'), 'a').close()


def deployed_versions(site):
    """Folder names of the published versions and their aliases, from mike's versions.json."""
    try:
        with open(os.path.join(site, 'versions.json'), encoding='utf-8') as f:
            entries = json.load(f)
    except FileNotFoundError:
        return set()
    return {name for entry in entries for name in [entry['version']] + entry.get('aliases', [])}


def redirect_version(page):
    """The folder mike's redirect page at the main address opens ('8' for url=8/), or None."""
    match = re.search(r'url=([^/"\s]+)/', page)
    return match.group(1) if match else None


def default_version(branch, remote):
    """
    The version the main address opens (None if it doesn't redirect to one yet). The
    published branch first: a local copy can be behind it.
    """
    for ref in (f'{remote}/{branch}', branch):
        result = subprocess.run(['git', 'show', f'{ref}:index.html'], cwd=REPO_ROOT,
                                capture_output=True, text=True, encoding='utf-8', errors='replace')
        if result.returncode == 0:
            return redirect_version(result.stdout)
    return None


def opens_newer_version(version, default):
    """True if the main address opens a newer major version than this one."""
    return bool(default and default.isdigit() and int(default) > int(version))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('version', help="the manual's folder: the major version, for example 8")
    parser.add_argument('--title', help='name in the version menu, for example 8.x (default: the version)')
    parser.add_argument('--default', action='store_true',
                        help='open this version at the main address (the newest stable release)')
    parser.add_argument('--push', action='store_true', help='publish: push the gh-pages branch')
    parser.add_argument('--branch', default='gh-pages')
    parser.add_argument('--remote', default='origin')
    args = parser.parse_args()

    if not re.fullmatch(r'\d+', args.version):
        sys.exit(f'The version must be a major version number, for example 8, not {args.version}')
    major = mycodo_major_version()
    if args.version != major:
        sys.exit(f'This branch is Mycodo {major}: its manual belongs in /{major}/, not /{args.version}/')
    title = args.title or args.version
    if not re.fullmatch(r'[\w .()-]+', title):
        sys.exit(f'Use letters, numbers, spaces, dots, dashes or parentheses in the title, not {title}')

    if args.default:
        default = default_version(args.branch, args.remote)
        if opens_newer_version(args.version, default):
            sys.exit(f'The main address opens the newer /{default}/. Publish /{args.version}/ without --default '
                     '(in the Deploy docs workflow, turn off "Open this version at https://kizniche.github.io/Mycodo/").')

    run('mike', 'deploy', args.version, '--title', title, '--branch', args.branch, '--remote', args.remote)
    if args.default:
        run('mike', 'set-default', args.version, '--branch', args.branch, '--remote', args.remote)

    if args.default or args.version == ROOT_VERSION:
        with tempfile.TemporaryDirectory() as tmp:
            site = os.path.join(tmp, 'site')
            run('git', 'worktree', 'add', site, args.branch)
            try:
                if args.version == ROOT_VERSION:
                    written = write_root_redirects(site, args.version, site_url(), deployed_versions(site))
                    print(f'{len(written)} redirect pages at the main address', flush=True)
                if args.default:
                    write_root_files(site, args.version)
                run('git', 'add', '--all', cwd=site)
                if subprocess.run(['git', 'diff', '--cached', '--quiet'], cwd=site).returncode:
                    run('git', 'commit', '--quiet', '-m', f'Main address: redirects and files for /{args.version}/',
                        cwd=site)
            finally:
                run('git', 'worktree', 'remove', '--force', site)

    if args.push:
        run('git', 'push', args.remote, args.branch)


if __name__ == '__main__':
    main()
