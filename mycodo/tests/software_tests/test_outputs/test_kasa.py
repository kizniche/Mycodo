# coding=utf-8
"""Tests for the Kasa Outputs and Input: reconnecting, error messages and stopping the RPC server."""
import asyncio
import logging
import socket
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from mycodo.inputs import kasa_energy_meter
from mycodo.outputs import (on_off_kasa_hs300_0_4_2, on_off_kasa_kp303_0_4_2,
                            on_off_kasa_plugs, on_off_kasa_rgb_bulbs)
from mycodo.tests.software_tests.hardware import make_module
from mycodo.utils import kasa_rpc

# Module, kasa class its RPC server uses, extra aio_rpc_server() arguments
OUTPUTS = [
    (on_off_kasa_plugs, 'SmartPlug', ()),
    (on_off_kasa_kp303_0_4_2, 'SmartStrip', (3,)),
    (on_off_kasa_hs300_0_4_2, 'SmartStrip', (6,)),
    (on_off_kasa_rgb_bulbs, 'SmartBulb', ()),
]
IDS = ['plug', 'kp303', 'hs300', 'bulb']


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def can_listen(port):
    """Whether another server could start on the port now (as the next Output would)."""
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(('127.0.0.1', port))
            sock.listen()
            return True
        except OSError:
            return False


def wait_for(condition, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


@pytest.fixture()
def kasa(fake_libraries):
    """Fake kasa and aio_msgpack_rpc libraries (module dependencies, not installed for the tests)."""
    return fake_libraries('kasa', 'aio_msgpack_rpc')


def start_rpc_server(module_file, extra, port):
    output = make_module(module_file.OutputModule, plug_address='192.0.2.10',
                         asyncio_rpc_port=port, output_setup=False, rpc_server_thread=None)
    started = threading.Event()
    output.rpc_server_thread = threading.Thread(
        target=output.aio_rpc_server, args=(started, asyncio.new_event_loop(), output.logger) + extra)
    output.rpc_server_thread.start()
    assert started.wait(5)
    return output


@pytest.mark.parametrize('module_file, kasa_class, extra', OUTPUTS, ids=IDS)
def test_stopping_frees_the_rpc_port(kasa, module_file, kasa_class, extra):
    """The Output can start again right away, as it does when its settings are saved."""
    port = free_port()
    output = start_rpc_server(module_file, extra, port)
    assert not can_listen(port)

    output.stop_output()

    assert not output.rpc_server_thread.is_alive()
    assert can_listen(port)


def stops_with_a_client_connected(module, port, stop):
    """From Python 3.12.1 on (3.13 on Trixie), Server.wait_closed() waits for open client
    connections, and the modules' calls leave theirs open, so stopping mustn't wait for it."""
    with socket.create_connection(('127.0.0.1', port)):
        time.sleep(0.2)  # The server accepts the connection
        started = time.time()
        stop()
        assert time.time() - started < 2
        assert not module.rpc_server_thread.is_alive()
        assert can_listen(port)


@pytest.mark.parametrize('module_file, kasa_class, extra', OUTPUTS, ids=IDS)
def test_stopping_with_a_client_connected(kasa, module_file, kasa_class, extra):
    port = free_port()
    output = start_rpc_server(module_file, extra, port)

    stops_with_a_client_connected(output, port, output.stop_output)


def test_energy_meter_stops_with_a_client_connected(kasa):
    port = free_port()
    meter = make_module(kasa_energy_meter.InputModule, logger=logging.getLogger('test_kasa'),
                        plug_address='192.0.2.10', asyncio_rpc_port=port, input_setup=False)
    started = threading.Event()
    meter.rpc_server_thread = threading.Thread(
        target=meter.aio_rpc_server, args=(started, asyncio.new_event_loop(), 'plug', meter.logger))
    meter.rpc_server_thread.start()
    assert started.wait(5)

    stops_with_a_client_connected(meter, port, meter.stop_input)


@pytest.mark.parametrize('module_file, kasa_class, extra', OUTPUTS, ids=IDS)
def test_connect_error_has_the_reason(kasa, module_file, kasa_class, extra):
    """Errors used to read 'Error: None' (the return value of traceback.print_exc())."""
    getattr(kasa['kasa'], kasa_class).return_value.update = AsyncMock(
        side_effect=OSError('Unable to connect to the device: 192.0.2.10'))
    output = start_rpc_server(module_file, extra, free_port())
    try:
        server = kasa['aio_msgpack_rpc'].Server.call_args.args[0]

        status, msg = asyncio.run(server.connect())

        assert status == 1
        assert msg == 'OSError: Unable to connect to the device: 192.0.2.10'
    finally:
        output.stop_output()


def plug_output(connects_on_call, state_startup=1):
    """A Kasa plug Output whose connect() succeeds on the given call (None: never)."""
    output = make_module(
        on_off_kasa_plugs.OutputModule, logger=logging.getLogger('test_kasa'), plug_address='192.0.2.10', asyncio_rpc_port=free_port(),
        output_setup=False, rpc_server_thread=None, status_update_period=0, unique_id='kasa-1',
        options_channels={'state_startup': {0: state_startup}, 'trigger_functions_startup': {0: False},
                          'state_shutdown': {0: None}})
    output.calls = []
    output.switched = []

    def connect(log_errors=True):
        output.calls.append(log_errors)
        if connects_on_call and len(output.calls) >= connects_on_call:
            output.output_setup = True

    def aio_rpc_server(started_evt, loop, logger):
        started_evt.set()

    output.connect = connect
    output.aio_rpc_server = aio_rpc_server
    output.outlet_change = output.switched.append
    output.setup_output_variables = lambda information: None
    return output


def no_sleep(monkeypatch, *modules):
    """Skip the waits between connection attempts in these modules only."""
    for module in modules:
        monkeypatch.setattr(module, 'time', SimpleNamespace(sleep=lambda seconds: None, time=time.time))


@pytest.fixture()
def no_waiting(monkeypatch):
    no_sleep(monkeypatch, on_off_kasa_plugs, kasa_rpc)


def test_connected_at_start(no_waiting):
    output = plug_output(connects_on_call=1)

    output.initialize()

    assert output.calls == [True]
    assert output.switched == [True]  # Startup state


def test_reconnects_when_the_device_comes_back(no_waiting, caplog):
    """The plug was off when Mycodo started (after a power cut): it's set up once it answers."""
    output = plug_output(connects_on_call=5)

    with caplog.at_level(logging.INFO):
        output.initialize()
        assert wait_for(lambda: output.switched)

    assert output.calls == [True, True, True, False, False]  # Retries log at debug
    assert output.is_setup()
    assert output.switched == [True]
    assert "Trying again every 30 seconds" in caplog.text
    assert "Connected to the device" in caplog.text


def test_reconnecting_stops_with_the_output(no_waiting):
    output = plug_output(connects_on_call=None)
    output.initialize()
    assert wait_for(lambda: len(output.calls) > 5)

    output.stop_output()
    calls = len(output.calls)
    time.sleep(0.05)

    assert len(output.calls) <= calls + 1
    assert output.switched == []


@pytest.mark.parametrize('module_file', [on_off_kasa_kp303_0_4_2, on_off_kasa_hs300_0_4_2], ids=IDS[1:3])
def test_strip_tries_three_times(monkeypatch, module_file):
    """connect() returned (None, '') from the outer scope, so the loop stopped after one try."""
    no_sleep(monkeypatch, module_file)
    retries = []
    monkeypatch.setattr(module_file, 'keep_connecting', lambda *args: retries.append(args))
    output = make_module(module_file.OutputModule, plug_address='192.0.2.10', asyncio_rpc_port=free_port(),
                         output_setup=False, rpc_server_thread=None)
    calls = []
    output.connect = lambda log_errors=True: calls.append(log_errors)
    output.aio_rpc_server = lambda started_evt, loop, logger, channels: started_evt.set()
    output.setup_output_variables = lambda information: None

    output.initialize()

    assert calls == [True, True, True]
    assert wait_for(lambda: retries)


def test_keep_connecting_survives_errors():
    module = SimpleNamespace(running=True, logger=logging.getLogger('test_kasa'))
    state = {'calls': 0, 'connected': False}
    connected = []

    def connect(log_errors=True):
        state['calls'] += 1
        if state['calls'] == 1:
            raise ConnectionRefusedError('RPC server not running')
        state['connected'] = True

    kasa_rpc.keep_connecting(module, connect, lambda: state['connected'], lambda: connected.append(1), period=0)

    assert state['calls'] == 2
    assert connected == [1]


def test_stop_rpc_server_reports_a_stuck_thread(monkeypatch, caplog):
    monkeypatch.setattr(kasa_rpc, 'STOP_TIMEOUT', 0.05)
    release = threading.Event()
    module = SimpleNamespace(logger=logging.getLogger('test_kasa'),
                             rpc_server_thread=threading.Thread(target=release.wait))
    module.rpc_server_thread.start()
    try:
        with caplog.at_level(logging.ERROR, logger='test_kasa'):
            kasa_rpc.stop_rpc_server(module)
        assert "didn't stop" in caplog.text
    finally:
        release.set()


def energy_meter(connects):
    meter = make_module(kasa_energy_meter.InputModule, logger=logging.getLogger('test_kasa'),
                        input_setup=False, rpc_server_thread=object(), connect_error=None)
    meter.channels_measurement = {channel: SimpleNamespace(is_enabled=channel == 2) for channel in range(4)}

    def connect(log_errors=True):
        assert log_errors is False
        if connects:
            meter.input_setup = True
        else:
            meter.connect_error = 'OSError: Unable to connect'

    meter.connect = connect
    meter.energy_stats = lambda: {'realtime': {'power_mw': 12500}}
    return meter


def test_energy_meter_reconnects():
    meter = energy_meter(connects=True)

    assert meter.get_measurement()[2]['value'] == 12.5


def test_energy_meter_still_offline(caplog):
    meter = energy_meter(connects=False)

    with caplog.at_level(logging.ERROR):
        assert meter.get_measurement() is None

    assert "Input not set up" in caplog.text
    assert "OSError: Unable to connect" in caplog.text
