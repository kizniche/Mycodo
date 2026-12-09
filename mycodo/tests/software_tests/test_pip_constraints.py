# coding=utf-8
"""Tests for the module dependency versions in install/constraints.txt."""
import mock
import pytest

from mycodo.mycodo_flask.utils import utils_general
from mycodo.utils import pip_constraints


@pytest.fixture()
def constraints(monkeypatch):
    monkeypatch.setattr(pip_constraints, '_constraints', {'smbus2': '0.4.1', 'adafruit-gpio': '1.0.3'})


def test_read_constraints(tmp_path):
    path = tmp_path / "constraints.txt"
    path.write_text("# comment\n\nsmbus2==0.4.1\nAdafruit_GPIO==1.0.3  # note\nnot a pin\n")
    assert pip_constraints.read_constraints(str(path)) == {'smbus2': '0.4.1', 'adafruit-gpio': '1.0.3'}


@pytest.mark.parametrize('install_id,expected', [
    ('smbus2', ('smbus2', '0.4.1')),                  # bare name: version from constraints
    ('Adafruit-GPIO', ('Adafruit-GPIO', '1.0.3')),    # name normalized for the lookup
    ('smbus2[extra]', ('smbus2', '0.4.1')),
    ('smbus2==0.5.0', ('smbus2', '0.5.0')),           # a module's own pin wins
    ('pkg[extra]==2.0', ('pkg', '2.0')),
    ('not-in-constraints', ('not-in-constraints', None)),
    ('git+https://github.com/x/y.git', ('git+https://github.com/x/y.git', None)),
])
def test_required_version(constraints, install_id, expected):
    assert pip_constraints.required_version(install_id) == expected


def dependencies_of(install_id):
    """return_dependencies() for one fake Input with one pip dependency."""
    fake_inputs = {'fake_input': {'dependencies_module': [('pip-pypi', 'json', install_id)]}}
    with mock.patch.object(utils_general, 'parse_input_information', return_value=fake_inputs):
        unmet, _, _ = utils_general.return_dependencies('fake_input')
    return unmet


@pytest.mark.parametrize('install_id,installed,unmet', [
    ('smbus2', '0.4.1', False),         # matches constraints.txt
    ('smbus2', '0.5.0', True),          # constraints.txt changed: reinstall on upgrade
    ('smbus2==0.5.0', '0.5.0', False),  # own pin
    ('unknown-pkg', '9.9', False),      # no version to compare
])
def test_return_dependencies_uses_constraints(constraints, install_id, installed, unmet):
    with mock.patch.object(utils_general, 'version', return_value=installed):
        assert bool(dependencies_of(install_id)) == unmet



@pytest.fixture()
def requirements(tmp_path):
    path = tmp_path / "requirements.txt"
    path.write_text("# Mycodo base\n-c constraints.txt\nrequests==2.34.2\n"
                    "influxdb_client[ciso]==1.50.0\nnot-installed-yet==1.0  # comment\n")
    return str(path)


def fake_distributions():
    """The installed packages, as importlib.metadata reports them."""
    from importlib import metadata
    from types import SimpleNamespace
    installed = {
        'requests': ('2.34.2', ['urllib3<3,>=1.21.1', 'idna<4,>=2.5', 'PySocks!=1.5.7,>=1.5.6; extra == "socks"']),
        'influxdb-client': ('1.50.0', ['urllib3>=1.26.0', 'reactivex>=4.0.4', 'ciso8601>=2.1.1; extra == "ciso"',
                                       'pandas>=1.0.0; extra == "extra"']),
        'urllib3': ('2.8.0', []), 'idna': ('3.10', []), 'reactivex': ('4.0.4', ['typing_extensions']),
        'typing-extensions': ('4.12.2', []), 'ciso8601': ('2.3.1', []),
    }

    def distribution(name):
        key = name.lower().replace('_', '-')
        if key not in installed:
            raise metadata.PackageNotFoundError(name)
        version, requires = installed[key]
        return SimpleNamespace(metadata={'Name': name}, version=version, requires=requires)
    return distribution


MYCODO = {'requests==2.34.2', 'influxdb_client==1.50.0', 'not-installed-yet==1.0', 'urllib3==2.8.0',
          'idna==3.10', 'reactivex==4.0.4', 'typing_extensions==4.12.2', 'ciso8601==2.3.1'}


@pytest.mark.parametrize('install_id, expected', [
    # A module's dependencies can't replace Mycodo's packages, including ones Mycodo
    # only gets through its requirements, like urllib3 (#1399)
    ('git+https://github.com/kizniche/rpi-power-monitor.git', MYCODO),
    ('smbus2', MYCODO),
    # A bare name of one of Mycodo's packages keeps Mycodo's version
    ('requests', MYCODO),
    # A module that pins one of them itself installs it as before
    ('requests==2.31.0', MYCODO - {'requests==2.34.2'}),
    ('urllib3==1.26.20', MYCODO - {'urllib3==2.8.0'}),
])
def test_core_constraints(requirements, install_id, expected):
    lines = pip_constraints.core_constraints(install_id, requirements, distribution=fake_distributions())
    assert set(lines) == expected
    assert len(lines) == len(set(lines))
    # Extras that aren't used (pandas, PySocks) aren't followed
    assert not [line for line in lines if line.lower().startswith(('pandas', 'pysocks'))]


def test_module_constraints_fit_mycodo_packages():
    """
    A version in install/constraints.txt for a package Mycodo itself uses (even
    indirectly) must be the version Mycodo has, or modules needing it couldn't
    install (module dependencies are installed with Mycodo's versions as constraints).
    """
    mycodo = {pip_constraints.package_name(line.split('==')[0]): line.split('==')[1]
              for line in pip_constraints.core_constraints('example-module')}
    assert len(mycodo) > 10  # Mycodo's requirements are installed where the tests run
    conflicts = {package: (version, mycodo[package])
                 for package, version in pip_constraints.read_constraints().items()
                 if package in mycodo and mycodo[package] != version}
    assert not conflicts, f"install/constraints.txt vs Mycodo's installed versions: {conflicts}"
