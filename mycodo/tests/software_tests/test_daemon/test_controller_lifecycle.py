# coding=utf-8
"""
Tests for activating, deactivating and restarting controllers in the daemon.

These check that each controller ID never has more than one running thread,
even when activate and deactivate calls overlap. No hardware or database is
used: the controller is a fake and the database session is mocked.
"""
import logging
import threading
import time
from contextlib import contextmanager

import pytest
from mock import MagicMock, patch

from mycodo.controllers.base_controller import AbstractController

CONT_ID = "1a2b3c4d-0000-0000-0000-000000000000"

# These tests depend on timing and share the FakeController class settings,
# so keep them on one worker when tests run in parallel.
pytestmark = pytest.mark.xdist_group("daemon_lifecycle")


class FakeController(AbstractController, threading.Thread):
    """Controller that starts slowly (init_delay) and counts its loops."""
    init_delay = 0.0
    init_error = False
    loop_delay = 0.0
    instances = []

    def __init__(self, ready, unique_id):
        threading.Thread.__init__(self)
        super().__init__(ready, unique_id=unique_id, name="test_fake_controller")
        self.sample_rate = 0.01
        self.loop_count = 0
        FakeController.instances.append(self)

    def setup_device_measurement(self, unique_id):
        pass  # No database

    def initialize_variables(self):
        time.sleep(self.init_delay)
        if self.init_error:
            raise RuntimeError("Simulated startup failure")
        self.mark_ready()

    def loop(self):
        self.loop_count += 1
        time.sleep(self.loop_delay)


def alive_instances():
    return [c for c in FakeController.instances if c.is_alive()]


@contextmanager
def fake_session_scope(_db_uri):
    yield MagicMock()


@pytest.fixture(scope="module")
def daemon_module():
    # The daemon module opens its log file when imported
    with patch("logging.FileHandler", return_value=logging.NullHandler()):
        import mycodo.mycodo_daemon as module
    return module


@pytest.fixture()
def daemon(daemon_module):
    FakeController.init_delay = 0.0
    FakeController.init_error = False
    FakeController.loop_delay = 0.0
    FakeController.instances = []

    daemon = daemon_module.DaemonController.__new__(daemon_module.DaemonController)
    daemon.logger = logging.getLogger("test_daemon")
    daemon.controller = {'Function': {}}
    daemon.controller_locks = {}
    daemon.controller_locks_lock = threading.Lock()
    daemon.determine_controller_type = lambda cont_id: 'Function'

    with patch.object(daemon_module, "CONTROLLER_TYPES", {'Function': (MagicMock(), FakeController)}), \
            patch.object(daemon_module, "session_scope", fake_session_scope), \
            patch.object(daemon_module, "CONTROLLER_READY_TIMEOUT_SEC", 1), \
            patch.object(daemon_module, "CONTROLLER_STOP_TIMEOUT_SEC", 1):
        yield daemon

    # Clean up any threads a test left running
    for controller in FakeController.instances:
        controller.stop_controller()
    for controller in FakeController.instances:
        controller.join(timeout=5)


def run_in_threads(*funcs):
    """Run each function in its own thread at the same time and return their results."""
    results = [None] * len(funcs)
    start = threading.Barrier(len(funcs))

    def worker(i, func):
        start.wait()
        results[i] = func()

    threads = [threading.Thread(target=worker, args=(i, f)) for i, f in enumerate(funcs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    return results


def test_activate_and_deactivate(daemon):
    status, _ = daemon.controller_activate(CONT_ID)
    assert status == 0
    assert len(alive_instances()) == 1

    status, _ = daemon.controller_deactivate(CONT_ID)
    assert status == 0
    assert len(alive_instances()) == 0
    assert CONT_ID not in daemon.controller['Function']


def test_concurrent_activations_start_one_controller(daemon):
    FakeController.init_delay = 0.3

    results = run_in_threads(
        lambda: daemon.controller_activate(CONT_ID),
        lambda: daemon.controller_activate(CONT_ID))

    statuses = sorted(status for status, _ in results)
    assert statuses == [0, 1]
    assert len(FakeController.instances) == 1
    assert len(alive_instances()) == 1


def test_activate_while_starting_does_not_start_second(daemon):
    """Activation arriving while the first one is still starting (the #1307 race)."""
    FakeController.init_delay = 0.5

    first = threading.Thread(target=daemon.controller_activate, args=(CONT_ID,))
    first.start()
    time.sleep(0.1)  # First activation is now inside initialize_variables()
    status, _ = daemon.controller_activate(CONT_ID)
    first.join(timeout=5)

    assert status == 1
    assert len(FakeController.instances) == 1
    assert len(alive_instances()) == 1


def test_deactivate_while_starting_stops_controller(daemon):
    FakeController.init_delay = 0.5

    activate = threading.Thread(target=daemon.controller_activate, args=(CONT_ID,))
    activate.start()
    time.sleep(0.1)  # Controller is still starting
    status, _ = daemon.controller_deactivate(CONT_ID)
    activate.join(timeout=5)

    assert status == 0
    assert len(alive_instances()) == 0


def test_stop_during_startup_never_loops():
    """A stop that arrives before startup finishes isn't undone when startup finishes."""
    FakeController.init_delay = 0.3
    FakeController.init_error = False
    FakeController.instances = []

    ready = threading.Event()
    controller = FakeController(ready, CONT_ID)
    controller.start()
    time.sleep(0.1)
    controller.stop_controller()
    controller.join(timeout=5)

    assert not controller.is_alive()
    assert controller.loop_count == 0
    assert ready.is_set()


def test_activate_after_deactivate(daemon):
    assert daemon.controller_activate(CONT_ID)[0] == 0
    assert daemon.controller_deactivate(CONT_ID)[0] == 0
    assert daemon.controller_activate(CONT_ID)[0] == 0

    assert len(FakeController.instances) == 2
    assert len(alive_instances()) == 1


def test_startup_error_does_not_hang(daemon):
    FakeController.init_error = True

    started = time.time()
    status, _ = daemon.controller_activate(CONT_ID)

    assert status == 1
    assert time.time() - started < 5
    FakeController.instances[0].join(timeout=5)
    assert len(alive_instances()) == 0


def test_startup_timeout(daemon):
    FakeController.init_delay = 2  # Longer than the 1 second timeout in the fixture

    status, _ = daemon.controller_activate(CONT_ID)
    assert status == 1

    controller = FakeController.instances[0]
    controller.join(timeout=5)
    assert not controller.is_alive()
    assert controller.loop_count == 0


def test_restart_leaves_one_controller(daemon):
    assert daemon.controller_activate(CONT_ID)[0] == 0
    status, _ = daemon.controller_restart(CONT_ID)

    assert status == 0
    assert len(FakeController.instances) == 2
    assert len(alive_instances()) == 1


def test_slow_stop_keeps_tracking_thread(daemon):
    """If a controller takes longer to stop than the timeout, it can't be started again yet."""
    FakeController.loop_delay = 3  # One loop() takes longer than the 1 second stop timeout

    assert daemon.controller_activate(CONT_ID)[0] == 0
    time.sleep(0.1)  # Let it enter loop()

    status, _ = daemon.controller_deactivate(CONT_ID)
    assert status == 1
    assert CONT_ID in daemon.controller['Function']

    status, message = daemon.controller_activate(CONT_ID)
    assert status == 1
    assert "still stopping" in message
    assert len(FakeController.instances) == 1


@pytest.mark.parametrize('failure', ['error', 'timeout'])
@pytest.mark.parametrize('startup', [False, True])
def test_failed_activation_is_set_inactive_except_at_startup(daemon, failure, startup):
    """
    The web interface shows what runs: a controller that doesn't start is set inactive
    again. At daemon startup it stays active, so it's tried again at the next start.
    """
    if failure == 'error':
        FakeController.init_error = True
    else:
        FakeController.init_delay = 2  # Longer than the 1 second timeout in the fixture

    with patch.object(daemon, 'set_inactive') as set_inactive:
        status, _ = daemon.controller_activate(CONT_ID, startup=startup)

    assert status == 1
    assert set_inactive.called is not startup


def test_started_controller_stays_active(daemon):
    with patch.object(daemon, 'set_inactive') as set_inactive:
        assert daemon.controller_activate(CONT_ID)[0] == 0
    set_inactive.assert_not_called()


def test_activation_refused_while_stopping_is_set_inactive(daemon):
    """
    The web interface sets a controller active before asking the daemon. If the previous
    thread is still stopping, the activation is refused and nothing runs once it has stopped.
    """
    FakeController.loop_delay = 3  # One loop() takes longer than the 1 second stop timeout
    assert daemon.controller_activate(CONT_ID)[0] == 0
    time.sleep(0.1)  # Let it enter loop()
    assert daemon.controller_deactivate(CONT_ID)[0] == 1

    with patch.object(daemon, 'set_inactive') as set_inactive:
        status, message = daemon.controller_activate(CONT_ID)

    assert status == 1
    assert "still stopping" in message
    set_inactive.assert_called_once()


def test_activation_refused_while_active_stays_active(daemon):
    assert daemon.controller_activate(CONT_ID)[0] == 0

    with patch.object(daemon, 'set_inactive') as set_inactive:
        status, message = daemon.controller_activate(CONT_ID)

    assert status == 1
    assert "already active" in message
    set_inactive.assert_not_called()


def test_stop_while_marking_ready_never_loops():
    """
    A stop that runs completely between mark_ready() checking stop_requested and setting
    running (possible at daemon shutdown) leaves running True: the loop must still not run.
    """
    class StoppedWhileMarkingReady(FakeController):
        def initialize_variables(self):
            self.stop_requested.set()
            self.running = True  # what mark_ready() sets after its check
            self.ready.set()

    FakeController.instances = []
    controller = StoppedWhileMarkingReady(threading.Event(), CONT_ID)
    controller.start()
    controller.join(timeout=5)
    alive = controller.is_alive()
    controller.running = False  # end it, if the loop did run

    assert not alive
    assert controller.loop_count == 0
