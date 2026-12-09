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


REQUIREMENTS_FILE = os.path.join(INSTALL_DIRECTORY, 'install', 'requirements.txt')


def core_constraints(install_id, path=REQUIREMENTS_FILE, distribution=None):
    """
    Constraint lines for installing a module dependency: every package Mycodo
    needs (install/requirements.txt and everything those require, at the
    versions installed now), so a module's dependencies can't replace them as
    a side effect. A package the module pins itself (package==version) is
    left out, so a module that pins one of them installs as it did before.
    """
    from importlib import metadata

    from packaging.requirements import Requirement

    distribution = distribution or metadata.distribution

    # Only a module's own pin (name==version) is exempt; a bare name keeps Mycodo's version
    requested = None
    if '==' in install_id and BARE_NAME.match(install_id.split('==')[0]):
        requested = package_name(re.sub(r'\[.*\]$', '', install_id.split('==')[0]))

    # Mycodo's requirements, with their extras: [(name, extras, pinned version)]
    to_visit = []
    with open(path) as f:
        for line in f:
            match = re.match(r'([A-Za-z0-9][A-Za-z0-9._\-]*)(\[[^\]]*\])?==([^\s;#]+)', line.strip())
            if match:
                extras = set(filter(None, (match.group(2) or '[]')[1:-1].replace(' ', '').split(',')))
                to_visit.append((match.group(1), extras, match.group(3)))

    versions = {}
    seen = set()
    while to_visit:
        name, extras, pinned = to_visit.pop(0)
        key = (package_name(name), frozenset(extras))
        if key in seen:
            continue
        seen.add(key)
        try:
            dist = distribution(name)
        except metadata.PackageNotFoundError:
            if pinned:  # not installed yet: keep requirements.txt's version
                versions.setdefault(package_name(name), (name, pinned))
            continue
        versions.setdefault(package_name(name), (dist.metadata['Name'], dist.version))
        for each in dist.requires or []:
            requirement = Requirement(each)
            # Follow a requirement if its marker applies here, with or without the extras used
            if requirement.marker and not any(
                    requirement.marker.evaluate({'extra': extra}) for extra in ({''} | extras)):
                continue
            to_visit.append((requirement.name, set(requirement.extras), None))

    return [f'{name}=={version}' for key, (name, version) in versions.items() if key != requested]


if __name__ == '__main__':
    # dependencies.sh: python -m mycodo.utils.pip_constraints <install_id> > file
    import sys
    print('\n'.join(core_constraints(sys.argv[1])))
