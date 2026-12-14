# coding=utf-8
"""Tests for the System and Mycodo RAM Input's web interface measurement."""
import logging
import os
import resource
import sys
from types import SimpleNamespace

import pytest

from mycodo.inputs import mycodo_ram
from mycodo.inputs.mycodo_ram import InputModule as MycodoRam

SERVICE = ['/opt/Mycodo/env/bin/python', '-m', 'gunicorn', '--workers', '1',
           '--bind', 'unix:/usr/local/mycodoflask.sock', 'start_flask_ui:app']


class FakeError(Exception):
    pass


def process(pid, ppid, cmdline, rss_kb=0):
    return SimpleNamespace(
        pid=pid, info={'pid': pid, 'ppid': ppid, 'cmdline': cmdline},
        memory_info=lambda: SimpleNamespace(rss=rss_kb * 1024))


@pytest.fixture()
def processes(monkeypatch):
    """Fakes psutil with the given processes and each one's peak RAM in kB."""
    def setup(running, peaks):
        fake = SimpleNamespace(process_iter=lambda attrs: iter(running), Error=FakeError)
        monkeypatch.setitem(sys.modules, 'psutil', fake)
        monkeypatch.setattr(mycodo_ram, 'peak_ram_kb', lambda p: peaks[p.pid])
    return setup


def test_web_interface_worker_ram(processes):
    """Counts gunicorn's worker, not its master or a search for the command."""
    processes([
        process(1, 0, ['/sbin/init']),
        process(100, 1, SERVICE),  # master
        process(101, 100, SERVICE),  # worker
        process(200, 1, ['/opt/Mycodo/env/bin/python', 'mycodo_daemon.py']),
        process(300, 299, ['pgrep', '-af', 'gunicorn .*start_flask_ui:app']),
    ], {100: 20000, 101: 150000, 300: 1000})

    assert mycodo_ram.frontend_ram() == 150.0


def test_web_interface_workers_added(processes):
    processes([process(100, 1, SERVICE), process(101, 100, SERVICE), process(102, 100, SERVICE)],
              {100: 20000, 101: 100000, 102: 50000})

    assert mycodo_ram.frontend_ram() == 150.0


def test_web_interface_with_process_titles(processes):
    """With setproctitle installed, gunicorn renames its processes."""
    processes([process(100, 1, ['gunicorn: master [start_flask_ui:app]']),
               process(101, 100, ['gunicorn: worker [start_flask_ui:app]'])],
              {100: 20000, 101: 120000})

    assert mycodo_ram.frontend_ram() == 120.0


def test_worker_that_exits_is_skipped(processes, monkeypatch):
    processes([process(100, 1, SERVICE), process(101, 100, SERVICE), process(102, 100, SERVICE)], {})

    def peak(p):
        if p.pid == 101:
            raise FakeError('no such process')
        return 80000
    monkeypatch.setattr(mycodo_ram, 'peak_ram_kb', peak)

    assert mycodo_ram.frontend_ram() == 80.0


def test_no_web_interface(processes):
    """With Docker, the web interface runs in another container."""
    processes([process(1, 0, ['/sbin/init']), process(None, 1, None)], {})

    assert mycodo_ram.frontend_ram() is None


@pytest.mark.skipif(not os.path.exists('/proc/self/status'), reason='needs Linux /proc')
def test_peak_ram_matches_getrusage():
    """VmHWM is what the old /ram page returned through getrusage(). At the peak
    itself getrusage() can be a few kB behind, so they're compared roughly."""
    kb = mycodo_ram.peak_ram_kb(SimpleNamespace(pid=os.getpid()))

    assert kb > 0
    assert kb == pytest.approx(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, rel=0.05)


def test_peak_ram_falls_back_to_current_ram():
    gone = SimpleNamespace(pid=-1, memory_info=lambda: SimpleNamespace(rss=2048 * 1024))

    assert mycodo_ram.peak_ram_kb(gone) == 2048


def make_input(monkeypatch, ram):
    """The Input with only the web interface channel enabled."""
    monkeypatch.setattr(mycodo_ram, 'frontend_ram', lambda: ram)
    memory = SimpleNamespace(available=0, used=0)
    monkeypatch.setitem(sys.modules, 'psutil', SimpleNamespace(virtual_memory=lambda: memory))
    sensor = MycodoRam(None, testing=True)
    sensor.channels_measurement = {channel: SimpleNamespace(is_enabled=channel == 3)
                                   for channel in range(4)}
    sensor.logger = logging.getLogger('test_mycodo_ram')
    return sensor


def test_measurement_has_web_interface_ram(monkeypatch):
    sensor = make_input(monkeypatch, 150.0)

    assert sensor.get_measurement()[3]['value'] == 150.0


def test_missing_web_interface_logged_once(monkeypatch, caplog):
    sensor = make_input(monkeypatch, None)

    with caplog.at_level(logging.WARNING, logger='test_mycodo_ram'):
        for _ in range(3):
            assert 'value' not in sensor.get_measurement()[3]

    assert len(caplog.records) == 1
    assert caplog.records[0].levelno == logging.WARNING
    assert "web interface isn't running" in caplog.records[0].getMessage()
