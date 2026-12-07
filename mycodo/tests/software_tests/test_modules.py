# coding=utf-8
"""
Load every built-in Input, Output, Function, Action and Widget and check
its information dictionary.

The app skips a module that fails to load (it only logs an error), so
without these tests a broken module just disappears from the web interface.
"""
import os
import re
from collections import Counter, namedtuple

import pytest

from mycodo.actions.base_action import AbstractFunctionAction
from mycodo.config import INSTALL_DIRECTORY
from mycodo.config_devices_units import MEASUREMENTS, UNITS
from mycodo.functions.base_function import AbstractFunction
from mycodo.inputs.base_input import AbstractInput
from mycodo.outputs.base_output import AbstractOutput
from mycodo.utils.actions import parse_action_information
from mycodo.utils.functions import parse_function_information
from mycodo.utils.inputs import parse_input_information
from mycodo.utils.modules import load_module_from_file
from mycodo.utils.outputs import parse_output_information
from mycodo.utils.pip_constraints import BARE_NAME, package_name, read_constraints
from mycodo.utils.widgets import parse_widget_information
from mycodo.widgets.base_widget import AbstractWidget

ModuleType = namedtuple(
    'ModuleType', 'info unique_key name_key class_name base_class class_required parse')

MODULE_TYPES = {
    'inputs': ModuleType('INPUT_INFORMATION', 'input_name_unique', 'input_name',
                         'InputModule', AbstractInput, True, parse_input_information),
    'outputs': ModuleType('OUTPUT_INFORMATION', 'output_name_unique', 'output_name',
                          'OutputModule', AbstractOutput, True, parse_output_information),
    'functions': ModuleType('FUNCTION_INFORMATION', 'function_name_unique', 'function_name',
                            'CustomModule', AbstractFunction, True, parse_function_information),
    'actions': ModuleType('ACTION_INFORMATION', 'name_unique', 'name',
                          'ActionModule', AbstractFunctionAction, True, parse_action_information),
    # Most widgets only render in the browser and have no class
    'widgets': ModuleType('WIDGET_INFORMATION', 'widget_name_unique', 'widget_name',
                          'WidgetModule', AbstractWidget, False, parse_widget_information),
}

# Files in the module directories that aren't modules
NOT_MODULES = {'__init__.py', 'sensorutils.py'}

# Spacers only add space in the web interface and have no class
NO_CLASS = {'inputs/input_spacer.py', 'outputs/output_spacer.py', 'functions/function_spacer.py'}

DEPENDENCY_TYPES = {'internal', 'pip-pypi', 'apt', 'bash-commands'}

# Option types that only display something and have no value, so no id
OPTION_TYPES_WITHOUT_ID = {'message', 'new_line'}


def module_dir(module_type):
    return os.path.join(INSTALL_DIRECTORY, 'mycodo', module_type)


def module_files(module_type):
    return sorted(
        file for file in os.listdir(module_dir(module_type))
        if file.endswith('.py') and file not in NOT_MODULES and not file.startswith('base_'))


def load(module_type, file):
    module, status = load_module_from_file(os.path.join(module_dir(module_type), file), module_type)
    assert module is not None, f"{module_type}/{file} failed to load:\n{status}"
    information = getattr(module, MODULE_TYPES[module_type].info, None)
    assert isinstance(information, dict), \
        f"{module_type}/{file} has no {MODULE_TYPES[module_type].info} dictionary"
    return module, information


ALL_FILES = [(module_type, file) for module_type in MODULE_TYPES for file in module_files(module_type)]


@pytest.mark.parametrize('module_type,file', ALL_FILES, ids=[f'{t}/{f}' for t, f in ALL_FILES])
def test_module(module_type, file):
    spec = MODULE_TYPES[module_type]
    module, information = load(module_type, file)

    assert information.get(spec.unique_key), f"'{spec.unique_key}' is missing or empty"
    assert information.get(spec.name_key), f"'{spec.name_key}' is missing or empty"

    module_class = getattr(module, spec.class_name, None)
    if f'{module_type}/{file}' in NO_CLASS:
        assert module_class is None, f"{file} now has a class: remove it from NO_CLASS"
    elif module_class is not None or spec.class_required:
        assert module_class is not None, f"class {spec.class_name} is missing"
        assert issubclass(module_class, spec.base_class), \
            f"{spec.class_name} is not a subclass of {spec.base_class.__name__}"

    dependencies = information.get('dependencies_module', [])
    assert isinstance(dependencies, list), "'dependencies_module' must be a list of tuples"
    for dependency in dependencies:
        assert isinstance(dependency, tuple) and len(dependency) == 3 and all(dependency), \
            f"dependency {dependency!r} must be a tuple of 3 non-empty items"
        assert dependency[0] in DEPENDENCY_TYPES, \
            f"dependency {dependency!r}: type must be one of {sorted(DEPENDENCY_TYPES)}"

    for options_key in ('custom_options', 'custom_channel_options', 'custom_commands'):
        options = information.get(options_key, [])
        for option in options:
            assert 'type' in option, f"{options_key}: option without a type: {option}"
            if option['type'] not in OPTION_TYPES_WITHOUT_ID:
                assert 'id' in option, f"{options_key}: {option['type']} option without an id"
        ids = [option['id'] for option in options if 'id' in option]
        duplicates = [option_id for option_id, count in Counter(ids).items() if count > 1]
        assert not duplicates, f"{options_key}: duplicate ids {duplicates}"

    if module_type == 'inputs':
        for channel, measurement in (information.get('measurements_dict') or {}).items():
            # Empty when the user sets the measurement (e.g. Linux Command)
            if measurement.get('measurement'):
                assert measurement['measurement'] in MEASUREMENTS, \
                    f"channel {channel}: unknown measurement '{measurement['measurement']}'"
            if measurement.get('unit'):
                assert measurement['unit'] in UNITS, f"channel {channel}: unknown unit '{measurement['unit']}'"


@pytest.mark.parametrize('module_type', MODULE_TYPES)
def test_unique_names_are_unique(module_type):
    spec = MODULE_TYPES[module_type]
    names = Counter()
    for file in module_files(module_type):
        _, information = load(module_type, file)
        names[information[spec.unique_key].lower()] += 1
    assert not [name for name, count in names.items() if count > 1]


@pytest.mark.parametrize('module_type', MODULE_TYPES)
def test_app_finds_every_module(module_type):
    """The app's own module list includes every built-in file."""
    found = {os.path.basename(details['file_path'])
             for details in MODULE_TYPES[module_type].parse(exclude_custom=True).values()}
    assert set(module_files(module_type)) - found == set()


# Built-in modules list a package name only, and its version is in
# install/constraints.txt. These still pin their own version, with the reason.
KNOWN_PINNED = {
    # The _0_4_2 Outputs exist for newer device firmware and use the newer library
    'python-kasa': 'separate modules for old and new Kasa firmware',
}

# Package names that built-in modules install at any version, with the reason
KNOWN_UNPINNED = {
    'wiringpi': 'not pinned before install/constraints.txt existed',
    'adafruit-circuitpython-ds3502': 'not pinned before install/constraints.txt existed',
}


def pip_dependencies():
    """[(module file, pip spec)] for every pip-pypi dependency of the built-in modules."""
    dependencies = []
    for module_type, file in ALL_FILES:
        _, information = load(module_type, file)
        for install_type, _, install_id in information.get('dependencies_module', []):
            if install_type == 'pip-pypi':
                dependencies.append((f'{module_type}/{file}', install_id))
    return dependencies


def pinned_versions(path):
    """{package: version} for every package==version line in a requirements or constraints file."""
    versions = {}
    with open(path) as f:
        for line in f:
            match = re.match(r'([A-Za-z0-9_.\-]+)(\[[^\]]*\])?==([^\s;#]+)', line.strip())
            if match:
                versions[package_name(match.group(1))] = match.group(3)
    return versions


def test_built_in_modules_only_pin_known_exceptions():
    """A version belongs in install/constraints.txt, so bumping it is a one-line change."""
    pinned = [(file, spec) for file, spec in pip_dependencies()
              if '==' in spec and package_name(spec.split('==')[0]) not in KNOWN_PINNED]
    assert not pinned, f"Move these versions to install/constraints.txt: {pinned}"


def test_module_packages_have_a_version_in_constraints():
    """Every package name a built-in module installs has its version in install/constraints.txt."""
    constraints = read_constraints()
    requirements = pinned_versions(os.path.join(INSTALL_DIRECTORY, 'install', 'requirements.txt'))
    missing = sorted({spec for file, spec in pip_dependencies()
                      if BARE_NAME.match(spec)
                      and package_name(BARE_NAME.match(spec).group(1)) not in constraints
                      and package_name(spec) not in requirements
                      and package_name(spec) not in KNOWN_UNPINNED})
    assert not missing, f"Add these packages to install/constraints.txt: {missing}"


def test_constraints_match_mycodo_requirements():
    """
    A module dependency at another version than Mycodo's own requirement
    would replace Mycodo's copy when it's installed.
    """
    constraints = read_constraints()
    requirements = pinned_versions(os.path.join(INSTALL_DIRECTORY, 'install', 'requirements.txt'))
    mismatches = {package: (version, requirements[package])
                  for package, version in constraints.items()
                  if package in requirements and requirements[package] != version}
    assert not mismatches, (
        f"install/constraints.txt and install/requirements.txt pin different versions "
        f"(constraints, requirements): {mismatches}")


def test_constraints_are_all_used():
    """A version nothing installs any more should be removed."""
    used = {package_name(BARE_NAME.match(spec).group(1))
            for _, spec in pip_dependencies() if BARE_NAME.match(spec)}
    unused = sorted(set(read_constraints()) - used)
    assert not unused, f"Nothing installs these, remove them from install/constraints.txt: {unused}"
