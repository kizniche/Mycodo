# coding=utf-8
"""Helpers for testing modules without hardware.

To fake a library a module imports in initialize(), use the fake_libraries
fixture in conftest.py.
"""
import logging
import sys
from unittest.mock import MagicMock


def fake_libraries(monkeypatch, *names):
    """
    Put a MagicMock in sys.modules for each library name (and its parent
    packages, e.g. RPi for RPi.GPIO). monkeypatch undoes it after the test.
    Returns a dict of the fakes by name.
    """
    fakes = {}
    for name in names:
        parts = name.split('.')
        for depth in range(1, len(parts) + 1):
            path = '.'.join(parts[:depth])
            if path not in fakes:
                fakes[path] = MagicMock()
                monkeypatch.setitem(sys.modules, path, fakes[path])
                if depth > 1:
                    setattr(fakes['.'.join(parts[:depth - 1])], parts[depth - 1], fakes[path])
    return fakes


def make_module(module_class, **attributes):
    """
    Build an Input, Output or Function without its database setup,
    as if initialize() had run.

    The module gets a logger and a MagicMock as its device, then the given
    attributes (e.g. options the methods under test read).
    """
    module = module_class.__new__(module_class)
    module.logger = logging.getLogger(module_class.__module__)
    module.device = MagicMock()
    module.running = True
    for name, value in attributes.items():
        setattr(module, name, value)
    return module
