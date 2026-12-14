# coding=utf-8
import copy

from mycodo.inputs.base_input import AbstractInput
from mycodo.mycodo_client import DaemonControl

# The web interface's processes: gunicorn running start_flask_ui:app
FRONTEND_COMMAND = ('gunicorn', 'start_flask_ui:app')

# Measurements
measurements_dict = {
    0: {
        'measurement': 'disk_space',
        'unit': 'MB',
        'name': 'System RAM Free'
    },
    1: {
        'measurement': 'disk_space',
        'unit': 'MB',
        'name': 'System RAM Used'
    },
    2: {
        'measurement': 'disk_space',
        'unit': 'MB',
        'name': 'Mycodo Backend RAM Used'
    },
    3: {
        'measurement': 'disk_space',
        'unit': 'MB',
        'name': 'Mycodo Frontend RAM Used'
    }
}

# Input information
INPUT_INFORMATION = {
    'input_name': 'System and Mycodo RAM',
    'input_name_unique': 'MYCODO_RAM',
    'input_manufacturer': 'Mycodo',
    'input_library': 'psutil, resource.getrusage()',
    'measurements_name': 'RAM Allocation',
    'measurements_dict': measurements_dict,

    'options_enabled': [
        'period',
        'measurements_select'
    ],

    'dependencies_module': [
        ('pip-pypi', 'psutil', 'psutil')
    ]
}


def peak_ram_kb(process):
    """A process's peak resident memory in kB (VmHWM, what getrusage() reports
    as ru_maxrss), or its current resident memory if that can't be read."""
    try:
        with open(f'/proc/{process.pid}/status') as status:
            for line in status:
                if line.startswith('VmHWM:'):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return process.memory_info().rss / 1024.0


def frontend_ram():
    """MB of RAM used by the web interface's worker processes (their peak, like the
    daemon's value), or None if the web interface isn't running on this system."""
    import psutil

    processes = []
    for process in psutil.process_iter(['pid', 'ppid', 'cmdline']):
        command = ' '.join(process.info['cmdline'] or [])
        if all(part in command for part in FRONTEND_COMMAND):
            processes.append(process)
    if not processes:
        return None

    # gunicorn's workers serve the pages; their parent is the gunicorn master
    pids = {process.info['pid'] for process in processes}
    workers = [p for p in processes if p.info['ppid'] in pids] or processes

    total_kb = 0
    for worker in workers:
        try:
            total_kb += peak_ram_kb(worker)
        except psutil.Error:  # The worker exited, for example a restart
            pass
    return total_kb / 1000.0


class InputModule(AbstractInput):
    """
    A sensor support class that measures ram used by the Mycodo daemon
    """
    def __init__(self, input_dev, testing=False):
        super().__init__(input_dev, testing=testing, name=__name__)

        self.control = None
        self.frontend_missing_logged = False

        if not testing:
            self.try_initialize()

    def initialize(self):
        self.control = DaemonControl()

    def get_measurement(self):
        """Gets the measurement in units by reading resource."""
        self.return_dict = copy.deepcopy(measurements_dict)

        import psutil

        try:
            system = psutil.virtual_memory()
            if self.is_enabled(0):
                self.value_set(0, system.available / (1024.0 ** 2))
            if self.is_enabled(1):
                self.value_set(1, system.used / (1024.0 ** 2))
        except:
            self.logger.exception("getting system ram")

        if self.is_enabled(2):
            self.value_set(2, self.control.ram_use())

        if self.is_enabled(3):
            try:
                ram = frontend_ram()
                if ram is not None:
                    self.value_set(3, ram)
                    self.frontend_missing_logged = False
                elif not self.frontend_missing_logged:
                    self.logger.warning(
                        "Mycodo Frontend RAM Used: the web interface isn't running on this "
                        "system (with Docker, it runs in another container)")
                    self.frontend_missing_logged = True
            except Exception:
                self.logger.exception("getting frontend ram usage")

        return self.return_dict
