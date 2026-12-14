# coding=utf-8
#
# on_off_hs300_0_4_2.py - Output for HS300
#
import asyncio
import random
import time
from threading import Event
from threading import Thread

from flask_babel import lazy_gettext

from mycodo.config_translations import TRANSLATIONS
from mycodo.databases.models import OutputChannel
from mycodo.outputs.base_output import AbstractOutput
from mycodo.utils.kasa_rpc import RECONNECT_SECONDS, error_text, keep_connecting, stop_rpc_server
from mycodo.utils.constraints_pass import constraints_pass_positive_or_zero_value
from mycodo.utils.constraints_pass import constraints_pass_positive_value
from mycodo.utils.database import db_retrieve_table_daemon

# Measurements
measurements_dict = {
    measure: {
        'measurement': 'duration_time',
        'unit': 's'
    }
    for measure in range(6)
}

channels_dict = {
    channel: {
        'types': ['on_off'],
        'name': f'Plug {channel + 1}',
        'measurements': [channel]
    }
    for channel in range(6)
}

# Output information
OUTPUT_INFORMATION = {
    'output_name_unique': 'hs300_0_4_2_alt_02',
    'output_name': "{}: Kasa HS300 6-Outlet WiFi Power Strip".format(lazy_gettext('On/Off')),
    'output_manufacturer': 'TP-Link',
    'input_library': 'python-kasa',
    'measurements_dict': measurements_dict,
    'channels_dict': channels_dict,
    'output_types': ['on_off'],

    'url_manufacturer': 'https://www.kasasmart.com/us/products/smart-plugs/kasa-smart-wi-fi-power-strip-hs300',

    'message': 'This output controls the 6 outlets of the Kasa HS300 Smart WiFi Power Strip. This is a variant that uses the latest python-kasa library. Note: if you see errors in the daemon log about the server starting, try changing the Asyncio RPC Port to another port.',

    'options_enabled': [
        'button_on',
        'button_send_duration'
    ],
    'options_disabled': ['interface'],

    'dependencies_module': [
        ('pip-pypi', 'kasa', 'python-kasa==0.5.0'),
        ('pip-pypi', 'aio_msgpack_rpc', 'aio_msgpack_rpc')
    ],

    'interfaces': ['IP'],

    'custom_options': [
        {
            'id': 'plug_address',
            'type': 'text',
            'default_value': '0.0.0.0',
            'required': True,
            'name': TRANSLATIONS['host']['title'],
            'phrase': TRANSLATIONS['host']['phrase']
        },
        {
            'id': 'status_update_period',
            'type': 'integer',
            'default_value': 300,
            'constraints_pass': constraints_pass_positive_or_zero_value,
            'required': True,
            'name': 'Status Update (Seconds)',
            'phrase': 'The period between checking if connected and output states. 0 disables.'
        },
        {
            'id': 'asyncio_rpc_port',
            'type': 'integer',
            'default_value': 18000 + random.randint(0, 900),
            'constraints_pass': constraints_pass_positive_value,
            'required': True,
            'name': 'Asyncio RPC Port',
            'phrase': 'The port to start the asyncio RPC server. Must be unique from other Kasa Outputs.'
        }
    ],

    'custom_channel_options': [
        {
            'id': 'name',
            'type': 'text',
            'default_value': 'Outlet Name',
            'required': True,
            'name': TRANSLATIONS['name']['title'],
            'phrase': TRANSLATIONS['name']['phrase']
        },
        {
            'id': 'state_startup',
            'type': 'select',
            'default_value': 0,
            'options_select': [
                (-1, 'Do Nothing'),
                (0, 'Off'),
                (1, 'On')
            ],
            'name': lazy_gettext('Startup State'),
            'phrase': 'Set the state when Mycodo starts'
        },
        {
            'id': 'state_shutdown',
            'type': 'select',
            'default_value': 0,
            'options_select': [
                (-1, 'Do Nothing'),
                (0, 'Off'),
                (1, 'On')
            ],
            'name': lazy_gettext('Shutdown State'),
            'phrase': 'Set the state when Mycodo shuts down'
        },
        {
            'id': 'trigger_functions_startup',
            'type': 'bool',
            'default_value': False,
            'name': lazy_gettext('Trigger Functions at Startup'),
            'phrase': 'Whether to trigger functions when the output switches at startup'
        },
        {
            'id': 'command_force',
            'type': 'bool',
            'default_value': False,
            'name': lazy_gettext('Force Command'),
            'phrase': 'Always send the command if instructed, regardless of the current state'
        },
        {
            'id': 'amps',
            'type': 'float',
            'default_value': 0.0,
            'required': True,
            'name': "{} ({})".format(lazy_gettext('Current'), lazy_gettext('Amps')),
            'phrase': 'The current draw of the device being controlled'
        }
    ]
}


class OutputModule(AbstractOutput):
    """An output support class that operates the Kasa KP303 and HS300 WiFi Power Strips."""

    def __init__(self, output, testing=False):
        super().__init__(output, testing=testing, name=__name__)

        self.strip = None
        self.rpc_server_thread = None
        self.status_thread = None
        self.timer_status_check = time.time()

        self.plug_address = None
        self.status_update_period = None
        self.asyncio_rpc_port = None

        self.setup_custom_options(
            OUTPUT_INFORMATION['custom_options'], output)

        output_channels = db_retrieve_table_daemon(
            OutputChannel).filter(OutputChannel.output_id == self.output.unique_id).all()
        self.options_channels = self.setup_custom_channel_options_json(
            OUTPUT_INFORMATION['custom_channel_options'], output_channels)

    def initialize(self):
        self.setup_output_variables(OUTPUT_INFORMATION)

        if not self.plug_address or self.plug_address == "0.0.0.0":
            self.logger.error("Plug address must be set")
            return

        started_evt = Event()

        loop = asyncio.new_event_loop()
        self.rpc_server_thread = Thread(
            target=self.aio_rpc_server, args=(started_evt, loop, self.logger, len(channels_dict)))
        self.rpc_server_thread.start()

        started_evt.wait()  # Wait for thread to either start running or error

        for _ in range(3):  # Attempt to connect 3 times
            self.connect()
            if self.output_setup:
                break
            time.sleep(2)

        if self.output_setup:
            self.on_connect()
        else:
            self.logger.warning(
                f"Couldn't connect to the device. Trying again every {RECONNECT_SECONDS} seconds.")
            Thread(target=keep_connecting, daemon=True,
                   args=(self, self.connect, self.is_setup, self.on_connect)).start()

    def on_connect(self):
        """Startup states, Triggers and status checks, once connected to the device."""
        for channel in range(len(channels_dict)):
            if self.options_channels['state_startup'][channel] == 1:
                self.outlet_change(channel, True)
            elif self.options_channels['state_startup'][channel] == 0:
                self.outlet_change(channel, False)

            if (self.options_channels['state_startup'][channel] in [0, 1] and
                    self.options_channels['trigger_functions_startup'][channel]):
                try:
                    self.check_triggers(self.unique_id, output_channel=channel)
                except Exception as err:
                    self.logger.error(
                        f"Could not check Trigger for channel {channel} of output {self.unique_id}: {err}")

        if self.status_update_period:
            self.status_thread = Thread(target=self.status_update)
            self.status_thread.start()

    def aio_rpc_server(self, started_evt, loop, logger, channels):
        import aio_msgpack_rpc
        from kasa import SmartStrip

        class KasaServer:
            """Communicates with the Kasa power strip"""

            def __init__(self, address_, channels_):
                self.strip = None
                self.address = address_
                self.channels = channels_

            async def connect(self):
                try:
                    self.strip = SmartStrip(self.address)
                    await self.strip.update()
                    return 0, f'Strip {self.strip.alias}: {self.strip.hw_info}'
                except Exception as err:
                    return 1, error_text(err)

            async def outlet_on(self, channel):
                try:
                    await self.strip.children[channel].turn_on()
                    return 0, "success"
                except Exception as err:
                    return 1, error_text(err)

            async def outlet_off(self, channel):
                try:
                    await self.strip.children[channel].turn_off()
                    return 0, "success"
                except Exception as err:
                    return 1, error_text(err)

            async def get_status(self):
                try:
                    await self.strip.update()
                    channel_stat = []
                    for channel in range(self.channels):
                        if self.strip.children[channel].is_on:
                            channel_stat.append(True)
                        else:
                            channel_stat.append(False)
                    return 0, channel_stat
                except Exception as err:
                    return 1, error_text(err)

        async def main(address, port, channels_):
            server = None
            try:
                server = await asyncio.start_server(
                    aio_msgpack_rpc.Server(KasaServer(address, channels_)),
                    host="127.0.0.1", port=port)
                started_evt.set()

                while self.running:
                    await asyncio.sleep(0.1)
            except Exception:
                logger.exception("Error starting asyncio RPC server")
                started_evt.set()
            finally:
                if server:
                    server.close()
                    await server.wait_closed()
                else:
                    logger.error("Asyncio RPC server couldn't start")

        logger.info("Starting asyncio RPC server...")

        try:
            asyncio.set_event_loop(loop)
            loop.run_until_complete(main(self.plug_address, self.asyncio_rpc_port, channels))
        except Exception:
            logger.exception("Asyncio RPC server")
        except KeyboardInterrupt:
            pass

        logger.info("Asyncio RPC server ended")

    def connect(self, log_errors=True):
        import aio_msgpack_rpc

        async def connect(port):
            client = aio_msgpack_rpc.Client(*await asyncio.open_connection("127.0.0.1", port))
            status, msg = await client.call("connect")
            if status:
                log = self.logger.error if log_errors else self.logger.debug
                log(f"Connecting to power strip: Error: {msg}")
            else:
                self.logger.debug(f"Connecting to power strip: {msg}")
                self.output_setup = True

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        asyncio.get_event_loop()
        loop.run_until_complete(connect(self.asyncio_rpc_port))

    def outlet_change(self, channel, state):
        import aio_msgpack_rpc

        async def outlet_change(port, channel_, state_):
            client = aio_msgpack_rpc.Client(*await asyncio.open_connection("127.0.0.1", port))

            if state_:
                status, msg = await client.call("outlet_on", channel_)
            else:
                status, msg = await client.call("outlet_off", channel_)

            if status:
                self.logger.error(f"Switching CH{channel_} {'ON' if state_ else 'OFF'}: Error: {msg}")
            else:
                self.output_states[channel] = state
                self.logger.debug(f"Switching CH{channel_} {'ON' if state_ else 'OFF'}: {msg}")

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        asyncio.get_event_loop()
        loop.run_until_complete(outlet_change(self.asyncio_rpc_port, channel, state))

    def status_update(self):
        import aio_msgpack_rpc

        while self.running:
            if self.timer_status_check < time.time():
                while self.timer_status_check < time.time():
                    self.timer_status_check += self.status_update_period

                self.logger.debug("Checking state of outlets")

                try:
                    async def get_status(port):
                        client = aio_msgpack_rpc.Client(*await asyncio.open_connection("127.0.0.1", port))

                        status, msg = await client.call("get_status")
                        if status:
                            self.logger.error(f"Status: Error: {msg}")
                        else:
                            self.logger.debug(f"Status: {msg}")
                            if msg:
                                for channel, state in enumerate(msg):
                                    self.output_states[channel] = state

                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)
                    asyncio.get_event_loop()
                    loop.run_until_complete(get_status(self.asyncio_rpc_port))
                except Exception as e:
                    self.logger.error(f"Could not query power strip status: {e}")

            time.sleep(1)

    def output_switch(self, state, output_type=None, amount=None, output_channel=None):
        if not self.is_setup():
            msg = "Error 101: Device not set up. See https://kizniche.github.io/Mycodo/8/Error-Codes#error-101 for more info."
            self.logger.error(msg)
            return msg

        try:
            if state == 'on':
                self.outlet_change(output_channel, True)
            elif state == 'off':
                self.outlet_change(output_channel, False)
        except Exception as err:
            self.logger.exception(f"State change error: {err}")

    def is_on(self, output_channel=None):
        if self.is_setup():
            if output_channel is not None and output_channel in self.output_states:
                return self.output_states[output_channel]
            else:
                return self.output_states

    def is_setup(self):
        return self.output_setup

    def stop_output(self):
        """Called when Output is stopped."""
        if self.is_setup():
            for channel in channels_dict:
                if self.options_channels['state_shutdown'][channel] == 1:
                    self.output_switch('on', output_channel=channel)
                elif self.options_channels['state_shutdown'][channel] == 0:
                    self.output_switch('off', output_channel=channel)
        self.running = False
        stop_rpc_server(self)
