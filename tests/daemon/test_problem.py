"""A module says what's wrong while it keeps running, and that it's right again."""

import pytest

from ..helpers import eventually

pytestmark = pytest.mark.anyio

# Says it hears nothing, then that it does, and measures all along
QUIET = """
from mycodo.module import Input

MODULE = {
    "kind": "input",
    "id": "quiet",
    "name": "Quiet",
    "period": 0.05,
    "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}],
}


class Quiet(Input):
    say = ""

    def measure(self):
        self.problem(Quiet.say)
        return {0: 20.0}
"""


async def test_a_problem_is_shown_while_it_runs_until_its_right(daemon, devices, registry, write_module):
    quiet = registry.add_file(write_module(QUIET, "quiet.py"), "builtin").cls
    device = devices.update(devices.add("input", "quiet").id, enabled=True)
    await daemon.start()
    await eventually(lambda: daemon.status_of(device.id) is not None and daemon.status_of(device.id).state == "running")
    quiet.say = "No message on tank/temp for 5 minutes"
    await eventually(lambda: daemon.status_of(device.id).state == "error")
    status = daemon.status_of(device.id)
    # Said once, though it's said at every measurement; and it still measures
    assert status.message == "No message on tank/temp for 5 minutes" and status.errors == 1
    measured = status.last_measured_at
    await eventually(lambda: daemon.status_of(device.id).last_measured_at != measured)
    assert daemon.status_of(device.id).state == "error" and daemon.status_of(device.id).errors == 1
    quiet.say = ""
    await eventually(lambda: daemon.status_of(device.id).state == "running")
