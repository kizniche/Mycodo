"""A running module's pins: named by its options, one device at a time, and given up when it stops."""

import logging
from types import SimpleNamespace

import httpx
import pytest

from mycodo import boards
from mycodo.daemon.api import create_app
from mycodo.daemon.context import DeviceBus
from mycodo.daemon.daemon import Daemon
from mycodo.hardware.gpio import Pins
from mycodo.hardware.i2c import Buses
from mycodo.module import ModuleError, PinInUse
from mycodo.web.daemon import DaemonClient

from ..hardware.test_gpio import PlayedChips, pwm_chip
from .test_daemon import eventually

pytestmark = pytest.mark.anyio
CM4 = boards.boards()["raspberry_pi_cm4"]

# Counts the times a switch closed since it was last asked
SWITCH = """
from mycodo.module import Input

MODULE = {
    "kind": "input",
    "id": "switch",
    "name": "Switch",
    "period": 0.05,
    "measurements": [{"channel": 0, "kind": "frequency", "unit": "hertz"}],
    "options": [{"id": "pin", "type": "gpio_pin", "label": "Pin", "required": True}],
}


class Switch(Input):
    def setup(self):
        self.pin = self.bus.input_pin(pull="up", debounce=0.01, edges=True)

    def measure(self):
        return {0: float(sum(1 for edge in self.pin.edges(0) if edge.rising))}
"""


@pytest.fixture
def chips():
    return PlayedChips()


@pytest.fixture
def pins(chips, tmp_path):
    return Pins(CM4, chips, sys=tmp_path / "sys", root=tmp_path)


def bus(pins, owner=("id-1", "Tank switch"), **options):
    return DeviceBus(SimpleNamespace(**options), Buses(), logging.getLogger("test"), lambda: False, pins, owner)


def test_a_module_gets_the_pin_its_option_names(pins, chips):
    device = bus(pins, pin="GPIO17", fan="GPIO18", other=None)
    relay = device.output_pin(active_low=True, on=True)
    assert chips.requests[0][:3] == ("pinctrl-bcm2711", 17, {"output": True, "active_low": True, "on": True})
    relay.off()
    # An option other than the one with the id pin is given
    device.input_pin(device._options.fan, pull="down")
    assert chips.requests[1][1] == 18 and chips.requests[1][2]["pull"] == "down"
    # Something that isn't a pin's name isn't taken for one
    with pytest.raises(ModuleError, match="A pin needs an option of type gpio_pin with a pin chosen"):
        device.output_pin(17)
    with pytest.raises(ModuleError, match="A pin needs an option of type gpio_pin"):
        bus(pins).output_pin()
    # Another device is told who has it
    with pytest.raises(PinInUse, match="GPIO17 is used by Tank switch"):
        bus(pins, ("id-2", "Other"), pin="GPIO17").output_pin()
    # When the device stops, its lines are let go of and its pins are free
    device.close()
    assert all(request[3].closed for request in chips.requests)
    bus(pins, ("id-2", "Other"), pin="GPIO17").output_pin()


def test_a_module_gets_pwm_or_is_told_what_to_run(pins, tmp_path):
    chip = pwm_chip(tmp_path, 1, "pwm-gpio", gpios=(7, 26, 0))
    device = bus(pins, pin="GPIO26", light="GPIO5")
    fan = device.pwm()
    fan.set(40, frequency=25000)
    assert (chip / "pwm0/duty_cycle").read_text() == "16000"
    with pytest.raises(ModuleError, match="PWM isn't set up for GPIO5. Run: sudo mycodo-admin hardware pwm GPIO5"):
        device.pwm(device._options.light)
    device.close()
    bus(pins, ("id-2", "Other"), pin="GPIO26").pwm()


async def test_the_daemon_runs_a_module_on_its_pin_and_says_who_has_which(
    database, registry, store, devices, write_module, chips, pins, tmp_path
):
    registry.add_file(write_module(SWITCH, "switch.py"), "builtin")
    assert registry.problems == {}
    pwm_chip(tmp_path, 1, "pwm-gpio", gpios=(7, 26, 0))
    daemon = Daemon(database, registry, store, pending_file=tmp_path / "pending.jsonl", write_interval=0.02, pins=pins)
    first = devices.update(
        devices.add("input", "switch", name="Tank switch", options={"pin": "GPIO17"}).id, enabled=True
    )
    second = devices.update(devices.add("input", "switch", name="Door", options={"pin": "gpio17"}).id, enabled=True)
    await daemon.start()
    try:
        # Each has tried by then: they don't start in the same instant
        await eventually(
            lambda: {daemon.status_of(device.id).state for device in (first, second)} == {"running", "error"}
        )
        states = {device.id: daemon.status_of(device.id) for device in (first, second)}
        running = next(device for device in (first, second) if states[device.id].state == "running")
        refused = second if running is first else first
        # One of the two has the pin, and the other says who
        assert states[refused.id].state == "error"
        assert states[refused.id].message.startswith(
            f"GPIO17 is used by {running.name}: one device has a pin at a time"
        )
        line = chips.requests[0][3]
        line.played = [(True, 1_000_000_000, 1), (False, 1_500_000_000, 2), (True, 2_000_000_000, 3)]
        await eventually(lambda: daemon.status_of(running.id).last_values == {0: 2.0})

        # What the pages ask for: the board, and each pin with who has it
        async with httpx.AsyncClient(transport=httpx.ASGITransport(create_app(daemon)), base_url="http://d") as api:
            said = (await api.get("/pins")).json()
        power = said["board"]["power"]
        assert said["board"] == {
            "power": power,
            "id": "raspberry_pi_cm4",
            "name": "Raspberry Pi Compute Module 4",
            "tested": True,
        }
        assert (len(power), power["1"], power["2"], power["39"]) == (12, "3.3 V", "5 V", "Ground")
        # What they're set to is read only when it's asked for
        assert "levels" not in said
        by_name = {pin["name"]: pin for pin in said["pins"]}
        assert len(by_name) == 28
        assert (by_name["GPIO17"]["holder"], by_name["GPIO17"]["device_id"]) == (running.name, running.id)
        assert by_name["GPIO17"]["header"] == 11 and by_name["GPIO0"]["reserved"] is True
        assert by_name["GPIO26"]["pwm"] == "software" and by_name["GPIO12"]["pwm_possible"] == "hardware"
        # The web server's line to the daemon gives the same
        client = DaemonClient(tmp_path / "unused.sock")
        client._client = httpx.AsyncClient(transport=httpx.ASGITransport(create_app(daemon)), base_url="http://d")
        assert await client.pins() == said
        await client.close()

        # Deactivated, the device gives its pin up, and the other gets it
        devices.update(running.id, enabled=False)
        await daemon.reload(running.id)
        assert line.closed
        await daemon.reload(refused.id)
        await eventually(lambda: daemon.status_of(refused.id).state == "running")
    finally:
        await daemon.stop()
    # Stopped: nothing is held
    assert all(request[3].closed for request in chips.requests)
    assert [state.holder for state in pins.states() if state.holder] == []


# Takes its pin, then finds its sensor isn't there. It closes nothing itself, as most modules don't.
FUSSY = """
from mycodo.module import Input, SetupError

MODULE = {
    "kind": "input",
    "id": "fussy",
    "name": "Fussy",
    "period": 0.05,
    "measurements": [{"channel": 0, "kind": "frequency", "unit": "hertz"}],
    "options": [{"id": "pin", "type": "gpio_pin", "label": "Pin", "required": True}],
}


class Fussy(Input):
    there = False
    broken = False

    def setup(self):
        self.pin = self.bus.input_pin()
        if not Fussy.there:
            raise SetupError("Nothing answers")

    def measure(self):
        if Fussy.broken:
            raise OSError("lost its way")
        return {0: float(self.pin.read())}
"""


async def test_a_module_that_starts_again_gets_its_pin_again(
    database, registry, store, devices, write_module, pins, tmp_path
):
    fussy = registry.add_file(write_module(FUSSY, "fussy.py"), "builtin").cls
    daemon = Daemon(database, registry, store, pending_file=tmp_path / "pending.jsonl", write_interval=0.02, pins=pins)
    device = devices.update(devices.add("input", "fussy", options={"pin": "GPIO17"}).id, enabled=True)
    await daemon.start()
    try:
        # What's wrong is what's said each time, not that the device has the pin already
        await eventually(lambda: daemon.status_of(device.id).errors >= 3)
        assert daemon.status_of(device.id).message.startswith("Nothing answers")
        fussy.there = True
        await eventually(lambda: daemon.status_of(device.id).state == "running")
        # Reads that fail in a row: set up again, with its pin
        fussy.broken = True
        await eventually(lambda: "set up again" in daemon.status_of(device.id).message)
        fussy.broken = False
        await eventually(lambda: daemon.status_of(device.id).state == "running")
    finally:
        await daemon.stop()
