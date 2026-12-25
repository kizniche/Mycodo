"""Values too old to be what they are now, and what answers on a device's bus."""

from datetime import UTC, datetime, timedelta

import pytest

from mycodo.web.ages import is_old
from mycodo.web.daemon import DaemonRefused

from . import test_devices
from .test_api import Api
from .test_devices import as_role

client, daemon = test_devices.client, test_devices.daemon


def test_when_a_value_is_old():
    # Two periods, and a little for a read that takes its time
    assert not is_old(34, "running", 15) and is_old(36, "running", 15)
    assert not is_old(2000, "running", 1200) and is_old(2500, "running", 1200)
    # In error: a read was missed already, but what came with the one that failed is new
    assert not is_old(14, "error", 15) and is_old(25, "error", 15)
    # As values come, or when they change: nothing new says nothing, while the device runs
    assert not is_old(9e6, "running", None) and not is_old(9e6, "running", 15, on_change=True)
    assert is_old(1, "error", None) and is_old(1, "unknown", 15, on_change=True)


@pytest.fixture
def gauge(client, daemon):
    added = client.post("/inputs/add", data={"csrf": client.csrf, "module": "gauge"})
    device = client.devices.get(added.headers["location"].split("/")[2].split("?")[0])
    device = client.devices.update(
        device.id, enabled=True, options={"label": "North", "i2c": {"bus": 1, "address": "0x48"}}
    )
    daemon.states[device.id] = {"state": "running", "message": "", "errors": 0}
    return device


def ago(seconds):
    return (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat()


def test_an_old_value_is_shown_as_old(client, daemon, gauge):
    first, second = (one.id for one in gauge.measurements[:2])
    # A period of 20 seconds
    daemon.values = {first: {"time": ago(10), "value": 21.5}, second: {"time": ago(3600), "value": 40.0}}
    for page in ("/inputs", f"/inputs/{gauge.id}"):
        text = client.get(page).text
        assert text.count(">old</span>") == 1, page
        assert text.index("21.5") < text.index(">old</span>")
    daemon.states[gauge.id] = {"state": "error", "message": "Nothing answers", "errors": 9}
    daemon.values[first]["time"] = ago(30)
    assert client.get("/inputs").text.count(">old</span>") == 2
    # The API says how old, and whether that's old
    admin = next(user for user in client.users.all() if user.name == "kyle")
    api = Api(client, client.users.add_api_key(admin.id, "tests")[0])
    said = api.get(f"/measurements/{second}/latest").json()
    assert said["old"] is True and 3599 < said["age"] < 3700
    daemon.states[gauge.id] = {"state": "running", "message": "", "errors": 0}
    assert api.get(f"/measurements/{first}/latest").json()["old"] is False


def asked(client, gauge, **chosen):
    form = {"csrf": client.csrf, "shown.i2c": "1", "option.i2c.bus": "1", "option.i2c.address": "0x48"}
    sent = form | {f"option.i2c.{name}": value for name, value in chosen.items()}
    return client.post(f"/inputs/{gauge.id}/bus/i2c", data=sent, headers={"HX-Request": "true"})


def test_what_answers_on_the_bus_is_shown(client, daemon, gauge):
    daemon.answers = {"found": ["0x48", "0x76"], "drivers": {"0x68": "rtc-ds1307"}}
    text = asked(client, gauge).text
    assert "Something answers at 0x48 on bus 1." in text and "this device" in text
    assert "<code>0x76</code>" in text and "rtc-ds1307" in text
    # One that's being read isn't asked, and is known to answer
    daemon.answers = {"found": ["0x76"], "in_use": {"0x48": [gauge.id]}}
    text = asked(client, gauge).text
    assert "0x48 on bus 1 is being read, and answers." in text and "Nothing answers at" not in text
    assert "<code>0x48</code>: this device" in text and text.index("0x48</code>") < text.index("0x76</code>")
    daemon.answers = {"found": ["0x48", "0x76"], "drivers": {"0x68": "rtc-ds1307"}}
    # What's chosen in the form is asked about, saved or not
    text = asked(client, gauge, bus="3", address="0x49").text
    assert daemon.asked[0] == 3 and "Nothing answers at 0x49 on bus 3." in text and "this device" not in text
    assert "belongs to the system" in asked(client, gauge, address="0x68").text
    daemon.answers = {"unasked": ["0x48"]}
    text = asked(client, gauge).text
    assert "can't ask whether anything is at 0x48" in text and "Nothing answers at" not in text
    daemon.answers = {"held_low": True, "found": ["0x48"]}
    text = asked(client, gauge).text
    assert "data line (SDA) is held low" in text and "Something answers" not in text
    daemon.answers = DaemonRefused("There's no I2C bus 7 on this system.")
    assert "There&#39;s no I2C bus 7 on this system." in asked(client, gauge, bus="7").text
    assert "Choose a bus first." in asked(client, gauge, bus="", address="0x48").text
    daemon.up = False
    assert "The daemon isn&#39;t running" in asked(client, gauge).text


def test_who_may_ask_a_bus_and_what_isnt_one(client, daemon, gauge):
    daemon.answers = {}
    form = {"csrf": client.csrf}
    assert client.post(f"/inputs/{gauge.id}/bus/label", data=form).status_code == 404
    assert client.post(f"/inputs/{gauge.id}/bus/nothing", data=form).status_code == 404
    as_role(client, "monitor")
    assert client.post(f"/inputs/{gauge.id}/bus/i2c", data={"csrf": client.csrf}).status_code == 403
