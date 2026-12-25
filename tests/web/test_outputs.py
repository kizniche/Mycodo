"""The pages for Outputs: their channels, switched, held and set up, and the API's channel addresses."""

import pytest

from mycodo.web.daemon import DaemonDown, DaemonRefused

from . import test_devices
from .test_api import Api
from .test_devices import as_role

# The pages' own fixtures: a browser logged in as the Admin, and the daemon as a test plays it
client, daemon = test_devices.client, test_devices.daemon


def running(client, daemon, module="gpio_on_off", **options):
    """An Output that's active, with what the daemon says its channel is at."""
    device = add_output(client, module, **options)
    client.devices.update(device.id, enabled=True)
    channel = device.channels[0]
    daemon.states[device.id] = {"state": "running", "message": "", "errors": 0}
    daemon.channel_states = {
        channel.id: {
            "channel": channel.id,
            "device": device.id,
            "number": 0,
            "label": device.name,
            "kind": channel.type,
            "state": "off",
            "amount": None,
            "since": "2026-12-20T08:00:00+00:00",
            "until": None,
            "by": "startup",
            "hold": None,
            "hold_by": "",
            "reported": None,
            "problem": "",
        }
    }
    return client.devices.get(device.id), channel


def add_output(client, module, **options):
    added = client.post("/outputs/add", data={"csrf": client.csrf, "module": module})
    assert added.status_code == 303 and added.headers["location"].startswith("/outputs/")
    device = client.devices.get(added.headers["location"].split("/")[2].split("?")[0])
    if options:
        device = client.devices.update(device.id, options=options)
    return device


def test_outputs_have_pages_of_their_own(client, daemon):
    assert '<a class="menu-item" href="/outputs"' in client.get("/inputs").text
    adding = client.get("/outputs/add").text
    assert "GPIO pin: on and off" in adding and "GPIO pin: PWM" in adding and "Gauge" not in adding
    assert "Search by name or maker" in adding
    assert "Nothing here yet." in client.get("/outputs").text
    relay = add_output(client, "gpio_on_off", pin="GPIO17")
    page = client.get(f"/outputs/{relay.id}").text
    # No measuring for an Output: its channels are switched
    assert "Measure now" not in page and "<h2>Channels</h2>" in page
    assert "Activate the Output to switch its channels." in page
    # Each channel's own settings, beside the module's options
    assert f'action="/outputs/{relay.id}/channels/{relay.channels[0].id}/settings"' in page
    assert "When Mycodo starts" in page and "how long the system was off isn't known" in page
    # An Input isn't an Output's page, and the other way round
    assert client.get(f"/inputs/{relay.id}").status_code == 404
    listed = client.get("/outputs").text
    assert "<th>Channels</th>" in listed and relay.name in listed


def test_a_channel_is_switched_from_its_page(client, daemon):
    relay, channel = running(client, daemon, pin="GPIO17")
    page = client.get(f"/outputs/{relay.id}").text
    assert '<span class="tag inactive">Off</span>' in page and "by startup" in page
    # Said by the script while the part waits for someone typing in it (hidden until then)
    assert '<p class="behind-note muted" role="status">' in page
    where = f"/outputs/{relay.id}/channels/{channel.id}"
    # From a page with its script: the channels again, with what changed
    on = client.post(f"{where}/set", data={"csrf": client.csrf, "state": "on"}, headers={"HX-Request": "true"})
    assert on.status_code == 200 and '<span class="tag running">On</span>' in on.text and "by the user kyle" in on.text
    assert daemon.switched[-1] == (channel.id, {"state": "on", "amount": None, "duration": None, "by": "the user kyle"})
    # On for a time
    client.post(
        f"{where}/set", data={"csrf": client.csrf, "state": "on", "duration": "90"}, headers={"HX-Request": "1"}
    )
    assert daemon.switched[-1][1]["duration"] == 90.0
    # Kept as it is by a limit: said, and nothing else
    daemon.refuse = DaemonRefused("Relay stays off for another 20 s: its shortest time off", kept=True)
    kept = client.post(f"{where}/set", data={"csrf": client.csrf, "state": "on"}, headers={"HX-Request": "1"})
    assert kept.status_code == 200 and "stays off for another 20 s" in kept.text
    daemon.refuse = DaemonDown()
    down = client.post(f"{where}/set", data={"csrf": client.csrf, "state": "on"}, headers={"HX-Request": "1"})
    assert "The daemon isn&#39;t running, so nothing can be switched." in down.text
    sent = len(daemon.switched)
    for typed in ("soon", "nan", "inf", "-inf"):
        wrong = client.post(
            f"{where}/set", data={"csrf": client.csrf, "state": "on", "duration": typed}, headers={"HX-Request": "1"}
        )
        assert "A duty cycle and a time are numbers" in wrong.text, typed
    assert len(daemon.switched) == sent
    # Without the page's script: back to the page, so reloading it sends nothing again
    plain = client.post(f"{where}/set", data={"csrf": client.csrf, "state": "off"})
    assert plain.status_code == 303 and plain.headers["location"] == f"/outputs/{relay.id}#channels"
    # And the page with why, when it isn't done
    daemon.refuse = DaemonRefused("Relay stays off for another 20 s: its shortest time off", kept=True)
    plain = client.post(f"{where}/set", data={"csrf": client.csrf, "state": "on"})
    assert plain.status_code == 409 and "<html" in plain.text and "stays off for another 20 s" in plain.text
    # Held, and released
    held = client.post(f"{where}/hold", data={"csrf": client.csrf, "hold": "off"}, headers={"HX-Request": "1"})
    assert "Held off by the user kyle" in held.text and "Release" in held.text and ">On<" not in held.text
    assert daemon.held[-1] == (channel.id, {"hold": "off", "by": "the user kyle"})
    released = client.post(f"{where}/hold", data={"csrf": client.csrf, "hold": ""}, headers={"HX-Request": "1"})
    assert daemon.held[-1][1]["hold"] is None and "Hold off" in released.text
    # A channel of another Output isn't this one's
    other, other_channel = running(client, daemon, pin="GPIO27")
    assert (
        client.post(f"/outputs/{relay.id}/channels/{other_channel.id}/set", data={"csrf": client.csrf}).status_code
        == 404
    )
    # The part that keeps itself up to date
    part = client.get(f"/outputs/{other.id}/channels")
    assert part.status_code == 200 and f'id="channel-{other_channel.id}"' in part.text


def test_a_pwm_channel_takes_a_duty_cycle_and_the_list_shows_it(client, daemon):
    fan, channel = running(client, daemon, "gpio_pwm", pin="GPIO18")
    where = f"/outputs/{fan.id}/channels/{channel.id}"
    answer = client.post(
        f"{where}/set", data={"csrf": client.csrf, "state": "on", "amount": "35"}, headers={"HX-Request": "1"}
    )
    assert daemon.switched[-1][1]["amount"] == 35.0 and "On 35 %" in answer.text
    listed = client.get("/outputs").text
    assert '<b class="good-text">On</b> 35 %' in listed
    # A row asks for itself again when the daemon says a channel changed
    assert 'data-on="status measurements channel"' in listed


def test_a_channels_own_settings(client, daemon):
    relay = add_output(client, "gpio_on_off", pin="GPIO17")
    fan = add_output(client, "gpio_pwm", pin="GPIO18")
    channel, fans = relay.channels[0], fan.channels[0]
    page = client.get(f"/outputs/{relay.id}").text
    # Never on together with: every other Output's channels
    assert f'value="{fans.id}"' in page and f'name="interlock" value="{channel.id}"' not in page
    form = {
        "csrf": client.csrf,
        "name": "Heater",
        "startup": "on",
        "shutdown": "keep",
        "min_on": "30",
        "min_off": "",
        "max_on": "3600",
        "interlock": fans.id,
        f"interlock_wait_{fans.id}": "5",
    }
    saved = client.post(f"/outputs/{relay.id}/channels/{channel.id}/settings", data=form)
    assert saved.status_code == 303 and saved.headers["location"] == f"/outputs/{relay.id}?saved=1#channel-{channel.id}"
    changed = client.devices.get(relay.id).channels[0]
    assert changed.name == "Heater"
    assert changed.settings == {
        "startup": "on",
        "shutdown": "keep",
        "min_on": 30.0,
        "min_off": 0.0,
        "max_on": 3600.0,
        "interlocks": [{"channel": fans.id, "wait": 5.0}],
    }
    # The daemon takes it up as the Output runs
    assert daemon.reloaded[-1] == relay.id
    # Said on one side, it's shown on the other, and can be changed on either
    fans_page = client.get(f"/outputs/{fan.id}").text
    assert f'name="interlock" value="{channel.id}" checked> {relay.name}' in fans_page
    assert f'name="interlock_wait_{channel.id}" value="5"' in fans_page
    # Deleting the other asks first
    asked = client.get(f"/outputs/{fan.id}/delete").text
    assert f'{relay.name} <span class="muted">(never on together with)</span>' in asked
    wrong = client.post(
        f"/outputs/{relay.id}/channels/{channel.id}/settings", data=form | {f"interlock_wait_{fans.id}": "a while"}
    )
    assert wrong.status_code == 400 and "Not saved: A time is a number of seconds" in wrong.text
    # A form without the name leaves the name as it is
    client.post(
        f"/outputs/{relay.id}/channels/{channel.id}/settings", data={k: v for k, v in form.items() if k != "name"}
    )
    assert client.devices.get(relay.id).channels[0].name == "Heater"
    # A PWM channel starts at a duty cycle
    duty = {"csrf": client.csrf, "startup": "duty", "startup_duty": "25", "shutdown": "off"}
    client.post(f"/outputs/{fan.id}/channels/{fans.id}/settings", data=duty)
    assert client.devices.get(fan.id).channels[0].settings["startup"] == 25.0
    for wrong, said in (
        ({"max_on": "a while"}, "A time is a number of seconds"),
        ({"min_on": "60", "max_on": "30"}, "The longest time on can&#39;t be shorter"),
        ({"startup": "last"}, "startup is one of off, on"),
    ):
        refused = client.post(f"/outputs/{relay.id}/channels/{channel.id}/settings", data=form | wrong)
        assert refused.status_code == 400 and said in refused.text, said


def test_who_may_do_what_with_a_channel(client, daemon, database):
    relay, channel = running(client, daemon, pin="GPIO17")
    where = f"/outputs/{relay.id}/channels/{channel.id}"
    as_role(client, "monitor")
    # Sees them, and switches and sets up nothing
    page = client.get(f"/outputs/{relay.id}").text
    assert "Hold off" not in page and f'{where}/set"' not in page
    # Its settings are shown, and can't be changed
    assert f'action="{where}/settings"' in page and "<fieldset disabled>" in page
    for action in ("set", "hold", "settings"):
        assert client.post(f"{where}/{action}", data={"csrf": client.csrf, "state": "on"}).status_code == 403
    assert not getattr(daemon, "switched", [])
    as_role(client, "editor")
    client.post(f"{where}/set", data={"csrf": client.csrf, "state": "on"}, headers={"HX-Request": "1"})
    assert daemon.switched[-1][1]["by"] == "the user editor"


def test_a_channels_news_reaches_the_pages(client, daemon):
    daemon.news = [{"type": "channel", "device": "a", "channel": "c", "state": "on"}]
    assert client.get("/live/events").text == (
        'retry: 5000\n\nevent: channel\ndata: {"device": "a"}\n\nevent: daemon\ndata: {"running": false}\n\n'
    )


@pytest.fixture
def api(client, daemon):
    admin = next(user for user in client.users.all() if user.name == "kyle")
    return Api(client, client.users.add_api_key(admin.id, "tests")[0])


def test_the_apis_channel_addresses(client, daemon, api):
    relay, channel = running(client, daemon, pin="GPIO17")
    listed = api.get("/channels").json()
    assert [(one["channel"], one["state"], one["kind"]) for one in listed] == [(channel.id, "off", "on_off")]
    assert api.get(f"/channels/{channel.id}").json()["by"] == "startup"
    assert api.get("/channels/no-such-channel").status_code == 404
    # Switched, for a time, and the answer says what it's at
    on = api.post(f"/channels/{channel.id}/set", json={"state": "on", "duration": 60})
    assert on.status_code == 200 and on.json()["state"] == "on"
    assert daemon.switched[-1][1] == {
        "state": "on",
        "amount": None,
        "duration": 60.0,
        "by": "the user kyle, through the API",
    }
    assert api.post(f"/channels/{channel.id}/set", json={"state": "sideways"}).status_code == 400
    assert api.post(f"/channels/{channel.id}/set", json={"on": True}).json()["errors"] == {
        "on": "There's no such field here"
    }
    # Kept as it is by a hold or a limit: 409 with why. Something wrong with the request: 400.
    daemon.refuse = DaemonRefused("Relay is held off by the user kyle: release it first", kept=True)
    kept = api.post(f"/channels/{channel.id}/set", json={"state": "on"})
    assert (kept.status_code, kept.json()) == (409, {"error": "Relay is held off by the user kyle: release it first"})
    daemon.refuse = DaemonRefused('A channel is set "on" or "off"')
    assert api.post(f"/channels/{channel.id}/set", json={}).status_code == 400
    # A channel that isn't there, or whose Output isn't running: 404, as asking for it is
    daemon.refuse = DaemonRefused("There's no such channel of an Output that's running", missing=True)
    assert api.post("/channels/no-such-channel/set", json={"state": "on"}).status_code == 404
    daemon.refuse = DaemonRefused("There's no such channel of an Output that's running", missing=True)
    assert api.post("/channels/no-such-channel/hold", json={"hold": "off"}).status_code == 404
    daemon.refuse = DaemonDown()
    assert api.post(f"/channels/{channel.id}/set", json={"state": "on"}).status_code == 503
    held = api.post(f"/channels/{channel.id}/hold", json={"hold": "off"})
    assert held.json()["hold"] == "off" and daemon.held[-1][1]["by"] == "the user kyle, through the API"
    assert api.post(f"/channels/{channel.id}/hold", json={"hold": None}).json()["hold"] is None
    # Its settings: changed without switching anything, and given with the device
    changed = api.patch(f"/channels/{channel.id}", json={"name": "Heater", "settings": {"max_on": 600}})
    assert changed.status_code == 200 and daemon.reloaded[-1] == relay.id
    (shown,) = changed.json()["channels"]
    assert (shown["name"], shown["type"], shown["settings"]["max_on"]) == ("Heater", "on_off", 600.0)
    wrong = api.patch(f"/channels/{channel.id}", json={"settings": {"startup": "last"}})
    assert (wrong.status_code, wrong.json()) == (400, {"error": "startup is one of off, on"})
    assert api.patch(f"/channels/{channel.id}", json={"name": None}).status_code == 400
    # An Output can be added through the API too
    added = api.post("/devices", json={"kind": "output", "module": "gpio_pwm", "options": {"pin": "GPIO18"}})
    assert added.status_code == 201 and added.json()["channels"][0]["type"] == "pwm"


def test_who_may_use_the_apis_channel_addresses(client, daemon):
    relay, channel = running(client, daemon, pin="GPIO17")
    monitor = Api(client, key_of_role(client, "monitor"))
    assert monitor.get("/channels").status_code == 200
    for method, path, body in (
        ("POST", f"/channels/{channel.id}/set", {"state": "on"}),
        ("POST", f"/channels/{channel.id}/hold", {"hold": "off"}),
        ("PATCH", f"/channels/{channel.id}", {"name": "Mine"}),
    ):
        assert monitor.ask(method, path, json=body).status_code == 403, path


def key_of_role(client, role_key):
    role = next(role for role in client.users.roles() if role.key == role_key)
    user = client.users.add(f"{role_key}-key", "another password", role.id)
    return client.users.add_api_key(user.id, "its key")[0]
