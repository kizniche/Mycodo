# coding=utf-8
"""Tests for relay board Outputs, with the boards mocked."""
import logging

import mock

from mycodo.outputs.on_off_piplates_relayplate import OutputModule as PiPlatesRelay
from mycodo.outputs.on_off_sparkfun_board_4_relays import OutputModule as SparkFunRelay


def make_output(module_class, **attributes):
    """Build an Output without its database setup, as if initialize() had run."""
    output = module_class.__new__(module_class)
    output.logger = logging.getLogger(__name__)
    output.device = mock.MagicMock()
    output.output_setup = True
    output.output_states = {}
    output.running = True
    for name, value in attributes.items():
        setattr(output, name, value)
    return output


def piplates_relay(on_state, state_shutdown):
    return make_output(
        PiPlatesRelay,
        board_address=0,
        options_channels={'on_state': on_state, 'state_shutdown': state_shutdown})


def test_piplates_switch_on_and_off():
    output = piplates_relay(on_state={2: True}, state_shutdown={})

    assert output.output_switch('on', output_channel=2) == 'success'
    output.device.relayON.assert_called_once_with(0, 3)
    assert output.is_on(output_channel=2)

    assert output.output_switch('off', output_channel=2) == 'success'
    output.device.relayOFF.assert_called_once_with(0, 3)
    assert not output.is_on(output_channel=2)


def test_piplates_switch_inverted_channel():
    output = piplates_relay(on_state={0: False}, state_shutdown={})

    assert output.output_switch('on', output_channel=0) == 'success'
    output.device.relayOFF.assert_called_once_with(0, 1)


def test_piplates_stop_applies_shutdown_states():
    on_state = {channel: True for channel in range(7)}
    state_shutdown = {channel: 0 for channel in range(7)}
    state_shutdown[1] = 1
    output = piplates_relay(on_state=on_state, state_shutdown=state_shutdown)

    output.stop_output()

    output.device.relayON.assert_called_once_with(0, 2)
    assert output.device.relayOFF.call_count == 6
    assert output.output_states[1] is True
    assert output.output_states[0] is False
    assert output.running is False


def test_sparkfun_stop_switches_channels_and_stops():
    state_shutdown = {0: 1, 1: 0, 2: None, 3: 0}
    output = make_output(SparkFunRelay, options_channels={'state_shutdown': state_shutdown})

    output.stop_output()

    output.device.set_relay_on.assert_called_once_with(1)
    assert output.device.set_relay_off.call_count == 2
    assert output.running is False
