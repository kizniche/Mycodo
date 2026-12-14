# coding=utf-8
"""Shared by the Kasa Inputs and Outputs, which talk to the device through a local RPC server."""
import time

RECONNECT_SECONDS = 30  # Between connection attempts while the device can't be reached
STOP_TIMEOUT = 5  # Seconds to wait for the RPC server to close its port


def error_text(err):
    """An exception as one line for the log, e.g. 'SmartDeviceException: Unable to connect ...'."""
    return f"{type(err).__name__}: {err}"


def keep_connecting(module, connect, is_connected, on_connect, period=RECONNECT_SECONDS):
    """
    Call connect() every period seconds until is_connected(), then on_connect(), while
    the module runs. For a device that was off or unreachable when the module started,
    for example after a power cut.
    """
    while module.running and not is_connected():
        for _ in range(period):
            if not module.running:
                return
            time.sleep(1)
        try:
            connect(log_errors=False)
        except Exception as err:
            module.logger.debug(f"Connecting: {error_text(err)}")

    if module.running and is_connected():
        module.logger.info("Connected to the device")
        on_connect()


def stop_rpc_server(module):
    """
    Wait for the RPC server thread to close its port. Call it after setting running to
    False, so the module can start again right away, for example after its settings change.
    """
    thread = getattr(module, 'rpc_server_thread', None)
    if thread and thread.is_alive():
        thread.join(STOP_TIMEOUT)
        if thread.is_alive():
            module.logger.error(f"The RPC server didn't stop within {STOP_TIMEOUT} seconds")
