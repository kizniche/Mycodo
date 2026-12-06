# coding=utf-8
"""
Load every built-in Input, Output, Function, Action and Widget and check
its information dictionary.

The app skips a module that fails to load (it only logs an error), so
without these tests a broken module just disappears from the web interface.
"""
import os
import re
from collections import Counter, defaultdict, namedtuple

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


# Packages that modules intentionally pin to different versions, with the reason
KNOWN_DIFFERENT_PINS = {
    # The _0_4_2 Outputs exist for newer device firmware and use the newer library
    'python-kasa': 'separate modules for old and new Kasa firmware',
}


def package_name(name):
    """Normalize a PyPI name (PEP 503): case-insensitive, -, _ and . are the same."""
    return re.sub(r'[-_.]+', '-', name).lower()


def module_pins():
    """{package: {version: [module files]}} for every pip-pypi dependency pinned with ==."""
    pins = defaultdict(lambda: defaultdict(list))
    for module_type, file in ALL_FILES:
        _, information = load(module_type, file)
        for install_type, _, install_id in information.get('dependencies_module', []):
            if install_type != 'pip-pypi':
                continue
            match = re.match(r'([A-Za-z0-9_.\-]+)(\[[^\]]*\])?==(\S+)$', install_id)
            if match:
                pins[package_name(match.group(1))][match.group(3)].append(f'{module_type}/{file}')
    return pins


def test_modules_pin_the_same_versions():
    """
    Installing a module's dependency replaces the version another module needs,
    and the other module then shows unmet dependencies.
    """
    conflicts = {package: {version: files for version, files in versions.items()}
                 for package, versions in module_pins().items()
                 if len(versions) > 1 and package not in KNOWN_DIFFERENT_PINS}
    assert not conflicts, f"Modules pin different versions of the same package: {conflicts}"


def test_module_pins_match_mycodo_requirements():
    """
    A module that pins a package Mycodo itself requires, at another version,
    would replace Mycodo's own copy when its dependencies are installed.
    """
    requirements = {}
    with open(os.path.join(INSTALL_DIRECTORY, 'install', 'requirements.txt')) as f:
        for line in f:
            match = re.match(r'([A-Za-z0-9_.\-]+)(\[[^\]]*\])?==([^\s;#]+)', line.strip())
            if match:
                requirements[package_name(match.group(1))] = match.group(3)
    mismatches = {package: dict(versions) for package, versions in module_pins().items()
                  if package in requirements and set(versions) != {requirements[package]}}
    assert not mismatches, (
        f"Modules pin packages that install/requirements.txt also pins, at other versions "
        f"(use the unpinned name instead): {mismatches}")
