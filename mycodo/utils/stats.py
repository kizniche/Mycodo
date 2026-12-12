# coding=utf-8
import csv
import hashlib
import logging
import os
import platform
import pwd
import resource
import struct
import time
from collections import OrderedDict

import distro
import geocoder
import requests

from mycodo.config import DOCKER_CONTAINER
from mycodo.config import ID_FILE
from mycodo.config import INSTALL_DIRECTORY
from mycodo.config import MYCODO_VERSION
from mycodo.config import STATS_CSV
from mycodo.config import STATS_DATABASE
from mycodo.config import STATS_HOST
from mycodo.config import STATS_PASSWORD
from mycodo.config import STATS_PORT
from mycodo.config import STATS_USER
from mycodo.databases.models import Actions
from mycodo.databases.models import AlembicVersion
from mycodo.databases.models import Conditional
from mycodo.databases.models import CustomController
from mycodo.databases.models import Input
from mycodo.databases.models import Method
from mycodo.databases.models import Output
from mycodo.databases.models import PID
from mycodo.databases.models import Trigger
from mycodo.databases.models import Widget
from mycodo.utils.database import db_retrieve_table_daemon

logger = logging.getLogger("mycodo.stats")


#
# Anonymous usage statistics collection and transmission
#

def escape_name(text):
    """Escape a measurement name or tag value for InfluxDB line protocol."""
    return (str(text).replace('\\', '\\\\').replace(' ', '\\ ')
            .replace(',', '\\,').replace('=', '\\=').replace('\n', '\\n'))


def field_value(value):
    """Format a field value for InfluxDB line protocol."""
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, int):
        return f'{value}i'
    if isinstance(value, float):
        return repr(value)
    escaped = str(value).replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')
    return f'"{escaped}"'


def stats_line_protocol(points):
    """The points from add_stat_dict() as InfluxDB line protocol, as the influxdb package wrote them."""
    lines = []
    for point in points:
        tags = ''.join(f',{escape_name(key)}={escape_name(value)}'
                       for key, value in sorted(point['tags'].items()) if value != '')
        fields = ','.join(f'{escape_name(key)}={field_value(value)}'
                          for key, value in sorted(point['fields'].items()))
        lines.append(f"{escape_name(point['measurement'])}{tags} {fields}")
    return ''.join(f'{line}\n' for line in lines)


def write_stats(points):
    """Send the points to the stats server (InfluxDB 1.x write API)."""
    response = requests.post(
        f'http://{STATS_HOST}:{STATS_PORT}/write',
        params={'db': STATS_DATABASE},
        data=stats_line_protocol(points).encode('utf-8'),
        headers={'Content-Type': 'application/octet-stream'},
        auth=(STATS_USER, STATS_PASSWORD),
        timeout=10)
    if response.status_code != 204:
        raise StatsServerError(f'{response.status_code} {response.text[:200]}')


class StatsServerError(Exception):
    """The stats server refused the write."""


def add_stat_dict(stats_dict, anonymous_id, measurement, value):
    """Format statistics data for entry into Influxdb database."""
    new_stat_entry = {
        "measurement": measurement,
        "tags": {
            "anonymous_id": anonymous_id
        },
        "fields": {
            "value": value
        }
    }
    stats_dict.append(new_stat_entry)
    return stats_dict


def add_update_csv(csv_file, key, value):
    """
    Either add or update the value in the statistics file with the new value.
    If the key exists, update the value.
    If the key doesn't exist, add the key and value.
    """
    temp_file_name = ''
    try:
        stats_dict = {key: value}
        temp_file_name = os.path.splitext(csv_file)[0] + '.bak'
        if os.path.isfile(temp_file_name):
            try:
                os.remove(temp_file_name)  # delete any existing temp file
            except OSError:
                pass  # no file to delete is normal
        os.rename(csv_file, temp_file_name)

        # create a temporary dictionary from the input file
        with open(temp_file_name, mode='r') as infile:
            reader = csv.reader(infile)
            header = next(reader)  # skip and save header
            temp_dict = OrderedDict((row[0], row[1]) for row in reader)

        # only add items from my_dict that weren't already present
        temp_dict.update({key: value for (key, value) in stats_dict.items()
                          if key not in temp_dict})

        # only update items from my_dict that are already present
        temp_dict.update({key: value for (key, value) in stats_dict.items()})

        # create updated version of file
        with open(csv_file, mode='w') as outfile:
            writer = csv.writer(outfile)
            writer.writerow(header)
            writer.writerows(temp_dict.items())

        uid_gid = pwd.getpwnam('mycodo').pw_uid
        os.chown(csv_file, uid_gid, uid_gid)
        os.chmod(csv_file, 0o664)
        os.remove(temp_file_name)  # delete backed-up original
    except Exception as except_msg:
        logger.exception("Could not update stat csv: {}".format(except_msg))
        try:
            os.remove(csv_file)
        except OSError:
            logger.debug("Could not delete file")
        try:
            os.remove(temp_file_name)
        except OSError:
            logger.debug("Could not delete file")
        recreate_stat_file()


def get_pi_revision():
    """Return the Raspberry Pi board revision ID from /proc/cpuinfo."""
    # Extract board revision from cpuinfo file
    revision = "0000"
    try:
        f = open('/proc/cpuinfo', 'r')
        for line in f:
            if line[0:8] == 'Revision':
                length = len(line)
                revision = line[11:length - 1]
        f.close()
    except Exception as e:
        logger.error("Exception in 'get_pi_revision' call. Error: "
                     "{err}".format(err=e))
        revision = "0000"
    return revision


def increment_stat(stat, amount):
    """
    Increment the value in the statistics file by amount

    """
    stat_dict = return_stat_file_dict(STATS_CSV)
    add_update_csv(STATS_CSV, stat, int(stat_dict[stat]) + amount)


def return_stat_file_dict(csv_file):
    """
    Read the statistics file and return as keys and values in a dictionary

    """
    with open(csv_file, mode='r') as infile:
        reader = csv.reader(infile)
        return OrderedDict((row[0], row[1]) for row in reader)


def get_anonymous_id():
    pid = "0"
    try:
        f = open('/proc/cpuinfo', 'r')
        for line in f:
            if line[0:6] == 'Serial':
              pid = line[10:26]
        f.close()
    except:
        pid = "ER"

    em = "0"
    try:
        f = open('/sys/class/net/eth0/address', 'r')
        for line in f:
            em = line
        f.close()
    except:
        em = "ER"

    try:
        hash_string = '{}_{}'.format(pid, em).encode('utf-8')
        anon_id = hashlib.sha256(hash_string).hexdigest()[:10]
    except:
        anon_id = '0000000000'

    return anon_id


def get_os_version():
    """The OS release number, for example 12.0 (Debian 12) or 24.04 (Ubuntu 24.04)."""
    try:
        return float(distro.version())
    except ValueError:
        return 0.0


def get_install_details():
    """
    The fields of the install_details point. The architecture is the kernel's:
    a 32-bit OS on a 64-bit kernel (the default on a Pi 4 or 5) reports aarch64,
    so python_bits says whether Mycodo itself runs 32-bit or 64-bit.
    """
    return {
        'architecture': platform.machine(),
        'python_bits': struct.calcsize('P') * 8,
        'python_version': platform.python_version(),
        'os_release': f'{distro.id()} {distro.version()}'.strip(),
        'docker': int(DOCKER_CONTAINER),
    }


def get_module_counts():
    """
    How many of each module type are in use, for example {'input:DHT22': 2}.
    Built-in module types are counted by name. Custom modules are only counted
    as '<kind>:custom', so their names, which could identify a person or a
    place, are never sent.
    """
    from mycodo.utils.actions import parse_action_information
    from mycodo.utils.functions import parse_function_information
    from mycodo.utils.inputs import parse_input_information
    from mycodo.utils.outputs import parse_output_information
    from mycodo.utils.widgets import parse_widget_information

    kinds = [
        ('input', Input, 'device', parse_input_information),
        ('output', Output, 'output_type', parse_output_information),
        ('function', CustomController, 'device', parse_function_information),
        ('action', Actions, 'action_type', parse_action_information),
        ('widget', Widget, 'graph_type', parse_widget_information),
    ]
    counts = {}
    for kind, table, column, parse_information in kinds:
        built_in = set(parse_information(exclude_custom=True))
        for each_row in db_retrieve_table_daemon(table):
            module_type = getattr(each_row, column)
            if not module_type:
                continue
            name = module_type if module_type in built_in else 'custom'
            key = f'{kind}:{name}'
            counts[key] = counts.get(key, 0) + 1
    return counts


def recreate_stat_file():
    """
    Create a statistics file with basic stats

    if anonymous_id is not provided, generate one

    """
    uid_gid = pwd.getpwnam('mycodo').pw_uid
    if not os.path.isfile(ID_FILE):
        anonymous_id = get_anonymous_id()
        with open(ID_FILE, 'w') as write_file:
            write_file.write('{}'.format(anonymous_id))
        os.chown(ID_FILE, uid_gid, uid_gid)
        os.chmod(ID_FILE, 0o664)

    new_stat_data = [
        ['stat', 'value'],
        ['id', get_anonymous_id()],
        ['uptime', 0.0],
        ['os_version', get_os_version()],
        ['RPi_revision', get_pi_revision()],
        ['Mycodo_revision', MYCODO_VERSION],
        ['master_branch', int(os.path.exists(os.path.join(INSTALL_DIRECTORY, '.master')))],
        ['alembic_version', 0],
        ['country', 'None'],
        ['daemon_startup_seconds', 0.0],
        ['ram_use_mb', 0.0],
        ['num_methods', 0],
        ['num_methods_in_pid', 0],
        ['num_setpoint_meas_in_pid', 0],
        ['num_pids', 0],
        ['num_pids_active', 0],
        ['num_relays', 0],
        ['num_sensors', 0],
        ['num_sensors_active', 0],
        ['num_conditionals', 0],
        ['num_conditionals_active', 0],
        ['num_triggers', 0],
        ['num_triggers_active', 0],
        ['num_functions', 0],
        ['num_functions_active', 0],
        ['num_actions', 0],
    ]

    with open(STATS_CSV, 'w') as csv_stat_file:
        write_csv = csv.writer(csv_stat_file)
        for row in new_stat_data:
            write_csv.writerow(row)
    os.chown(STATS_CSV, uid_gid, uid_gid)
    os.chmod(STATS_CSV, 0o664)


def send_anonymous_stats(start_time):
    """
    Send anonymous usage statistics

    Example use:
        current_stat = return_stat_file_dict(csv_file)
        add_update_csv(csv_file, 'stat', current_stat['stat'] + 5)
    """
    try:
        # Prepare stats before sending
        uptime = (time.time() - start_time) / 86400.0  # Days
        add_update_csv(STATS_CSV, 'uptime', uptime)

        version_num = db_retrieve_table_daemon(
            AlembicVersion, entry='first')
        version_send = version_num.version_num if version_num else 'None'
        add_update_csv(STATS_CSV, 'alembic_version', version_send)

        outputs = db_retrieve_table_daemon(Output)
        add_update_csv(STATS_CSV, 'num_relays', outputs.count())

        inputs = db_retrieve_table_daemon(Input)
        add_update_csv(STATS_CSV, 'num_sensors', inputs.count())
        add_update_csv(STATS_CSV, 'num_sensors_active',
                       inputs.filter(Input.is_activated.is_(True)).count())

        conditionals = db_retrieve_table_daemon(Conditional)
        add_update_csv(STATS_CSV, 'num_conditionals', conditionals.count())
        add_update_csv(STATS_CSV, 'num_conditionals_active',
                       conditionals.filter(Conditional.is_activated.is_(True)).count())

        pids = db_retrieve_table_daemon(PID)
        add_update_csv(STATS_CSV, 'num_pids', pids.count())
        add_update_csv(STATS_CSV, 'num_pids_active',
                       pids.filter(PID.is_activated.is_(True)).count())

        triggers = db_retrieve_table_daemon(Trigger)
        add_update_csv(STATS_CSV, 'num_triggers', triggers.count())
        add_update_csv(STATS_CSV, 'num_triggers_active',
                       triggers.filter(Trigger.is_activated.is_(True)).count())

        functions = db_retrieve_table_daemon(CustomController)
        add_update_csv(STATS_CSV, 'num_functions', functions.count())
        add_update_csv(STATS_CSV, 'num_functions_active',
                       functions.filter(CustomController.is_activated.is_(True)).count())

        actions = db_retrieve_table_daemon(Actions)
        add_update_csv(STATS_CSV, 'num_actions', actions.count())

        methods = db_retrieve_table_daemon(Method)
        add_update_csv(STATS_CSV, 'num_methods', methods.count())
        add_update_csv(STATS_CSV, 'num_methods_in_pid',
                       pids.filter(PID.setpoint_tracking_type == 'method').count())
        add_update_csv(STATS_CSV, 'num_setpoint_meas_in_pid',
                       pids.filter(PID.setpoint_tracking_type == 'input-math').count())

        country = geocoder.ip('me').country
        if not country:
            country = 'None'
        add_update_csv(STATS_CSV, 'country', country)
        add_update_csv(STATS_CSV, 'ram_use_mb',
                       resource.getrusage(
                           resource.RUSAGE_SELF).ru_maxrss / float(1000))

        add_update_csv(STATS_CSV, 'Mycodo_revision', MYCODO_VERSION)
        # Refreshed on every send: the OS can be upgraded, and an SD card moved to another Pi
        add_update_csv(STATS_CSV, 'os_version', get_os_version())
        add_update_csv(STATS_CSV, 'RPi_revision', get_pi_revision())
        add_update_csv(STATS_CSV, 'master_branch', int(os.path.exists(os.path.join(INSTALL_DIRECTORY, '.master'))))

        # Combine stats into list of dictionaries
        new_stats_dict = return_stat_file_dict(STATS_CSV)
        formatted_stat_dict = []
        for each_key, each_value in new_stats_dict.items():
            if each_key != 'stat':  # Do not send header row
                formatted_stat_dict = add_stat_dict(formatted_stat_dict,
                                                    new_stats_dict['id'],
                                                    each_key,
                                                    each_value)

        # Typed fields, one point each: install details and module types in use.
        # Each is left out on its own if it fails, so the other statistics are still sent.
        try:
            formatted_stat_dict.append({
                "measurement": "install_details",
                "tags": {"anonymous_id": new_stats_dict['id']},
                "fields": get_install_details()})
        except Exception:
            logger.exception("Statistics: could not get the install details")
        try:
            module_counts = get_module_counts()
            if module_counts:
                formatted_stat_dict.append({
                    "measurement": "module_counts",
                    "tags": {"anonymous_id": new_stats_dict['id']},
                    "fields": module_counts})
        except Exception:
            logger.exception("Statistics: could not count the module types in use")

        # Send stats to secure, remote influxdb server (only write permission)
        write_stats(formatted_stat_dict)
        logger.debug("Sent anonymous usage statistics")
        return 0
    except (requests.ConnectionError, requests.Timeout):
        logger.debug("Could not send anonymous usage statistics: Connection "
                     "timed out (expected if there's no internet or the "
                     "server is down)")
    except StatsServerError as except_msg:
        logger.error("Statistics: InfluxDB server error: {}".format(except_msg))
    except Exception as except_msg:
        logger.exception(
            "Could not send anonymous usage statistics: {err}".format(
                err=except_msg))
    return 1
