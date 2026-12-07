# coding=utf-8
"""
Versions of the PyPI packages that built-in modules depend on, from
install/constraints.txt. Modules list a package name only; a module that
pins its own version (package==version) is installed with that version.
"""
import os
import re

from mycodo.config import INSTALL_DIRECTORY

CONSTRAINTS_FILE = os.path.join(INSTALL_DIRECTORY, 'install', 'constraints.txt')

# A package name, optionally with extras, and nothing else (no version, URL or path)
BARE_NAME = re.compile(r'^([A-Za-z0-9][A-Za-z0-9._\-]*)(\[[^\]]*\])?$')

_constraints = None


def package_name(name):
    """Normalize a PyPI name (PEP 503): case-insensitive, -, _ and . are the same."""
    return re.sub(r'[-_.]+', '-', name).lower()


def read_constraints(path=CONSTRAINTS_FILE):
    """{normalized package name: version} from a constraints file."""
    constraints = {}
    try:
        with open(path) as f:
            for line in f:
                line = line.split('#')[0].strip()
                match = re.match(r'([A-Za-z0-9._\-]+)==(\S+)$', line)
                if match:
                    constraints[package_name(match.group(1))] = match.group(2)
    except FileNotFoundError:
        pass
    return constraints


def constraints():
    """The constraints, read once."""
    global _constraints
    if _constraints is None:
        _constraints = read_constraints()
    return _constraints


def required_version(install_id):
    """
    The version a pip-pypi dependency needs, as (distribution name, version):
    its own pin, or the constraints version for a bare name. Version is None
    if any version is fine.
    """
    if '==' in install_id:
        name, version = install_id.split('==', 1)
        return re.sub(r'\[.*\]$', '', name), version
    match = BARE_NAME.match(install_id)
    if match:
        return match.group(1), constraints().get(package_name(match.group(1)))
    return install_id, None
