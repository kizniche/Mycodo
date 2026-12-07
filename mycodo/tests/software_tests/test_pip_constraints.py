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
