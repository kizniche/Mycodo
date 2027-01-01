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
    # With nothing added yet, the overview says what each kind is
    empty = client.get("/devices").text
    assert "An Input reads something" in empty and "An Output switches something" in empty
    assert "A Function makes things happen by itself" in empty
    relay = add_output(client, "gpio_on_off", pin="GPIO17")
    page = client.get(f"/outputs/{relay.id}").text
    # No measuring for an Output: its channels are switched
    assert "Measure now" not in page and "<h2>Channels</h2>" in page
    assert "Activate the Output to switch its channels." in page
    # Each channel's own settings, beside the module's options
    assert f'action="/outputs/{relay.id}/channels/{relay.channels[0].id}/settings"' in page
    assert (
        "each time Mycodo starts or the Output is activated" in page
        and "Nothing can be switched in a power cut" in page
    )
    # What each button does is said once they can be pressed
    assert "What the buttons do" not in page
    client.devices.update(relay.id, enabled=True)
    assert "What the buttons do" in client.get(f"/outputs/{relay.id}").text
    client.devices.update(relay.id, enabled=False)
    # An Input isn't an Output's page, and the other way round
    assert client.get(f"/inputs/{relay.id}").status_code == 404
    listed = client.get("/outputs").text
    assert "<th>Channels</th>" in listed and relay.name in listed


def test_a_channel_is_switched_from_its_page(client, daemon):
    relay, channel = running(client, daemon, pin="GPIO17")
    page = client.get(f"/outputs/{relay.id}").text
    assert '<span class="tag inactive">Off</span>' in page and "as it started" in page
    # One that was held off when Mycodo stopped starts so
    daemon.channel_states[channel.id]["by"] = "startup (held by dev)"
    assert "as it started (held by dev)" in client.get(f"/outputs/{relay.id}").text
    # Deleting it says what its channels are left at
    assert "Left as it is" in client.get(f"/outputs/{relay.id}/delete").text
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


def test_an_output_that_switches_others(client, daemon):
    lamp, fan = (add_output(client, "gpio_on_off", pin=pin) for pin in ("GPIO17", "GPIO27"))
    chosen = [
        {"channel": {"channel": lamp.channels[0].id}},
        {"channel": {"channel": fan.channels[0].id}, "invert": True},
    ]
    both, channel = running(client, daemon, "linked_outputs", outputs=chosen)
    page = client.get(f"/outputs/{both.id}").text
    assert "Not all of its outputs" not in page
    # Its outputs have states of their own to start and stop as
    assert "Starting this one switches nothing" in page and "When it's deactivated" in page
    assert "each time Mycodo starts" not in page
    # What's set here doesn't keep anyone from one of them
    note = "only count for what goes through this one"
    assert note in page and note not in client.get(f"/outputs/{lamp.id}").text
    daemon.channel_states[channel.id] |= {"partly": True, "state": "on"}
    assert '<span class="tag inactive">Not all of its outputs</span>' in client.get(f"/outputs/{both.id}").text
    assert "Activate the Output" in client.get(f"/outputs/{lamp.id}").text
    # One of its list isn't deleted without a word
    assert both.name in client.get(f"/outputs/{lamp.id}/delete").text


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
        "default": "on",
        "shutdown": "keep",
        "min_on": "30",
        "min_off": "",
        "max_on": "3600",
        "after_max_on": "rest",
        "after_max_on_rest": "600",
        "interlock": fans.id,
        f"interlock_wait_{fans.id}": "5",
    }
    saved = client.post(f"/outputs/{relay.id}/channels/{channel.id}/settings", data=form)
    assert saved.status_code == 303 and saved.headers["location"] == f"/outputs/{relay.id}?saved=1#channel-{channel.id}"
    changed = client.devices.get(relay.id).channels[0]
    assert changed.name == "Heater"
    assert changed.settings == {
        "default": "on",
        "shutdown": "keep",
        "min_on": 30.0,
        "min_off": 0.0,
        "max_on": 3600.0,
        "after_max_on": 600.0,
        "order": [],
        "force": False,
        "record_inverted": False,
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
    assert f'{relay.name} <span class="muted">(Never on together with it)</span>' in asked
    wrong = client.post(
        f"/outputs/{relay.id}/channels/{channel.id}/settings", data=form | {f"interlock_wait_{fans.id}": "a while"}
    )
    assert wrong.status_code == 400 and "Not saved: A time is a number of seconds" in wrong.text
    # A form without the name leaves the name as it is
    client.post(
        f"/outputs/{relay.id}/channels/{channel.id}/settings", data={k: v for k, v in form.items() if k != "name"}
    )
    assert client.devices.get(relay.id).channels[0].name == "Heater"
    assert "Left as it is" in page and "Force Command" in page and "Record the duty cycle inverted" not in page
    assert "Record the duty cycle inverted" in fans_page
    # A box that isn't ticked is said by the form, and one that isn't on it stays
    flags = {"flag": ["force", "record_inverted"], "force": "true", "record_inverted": "true", "default": "on"}
    where = f"/outputs/{fan.id}/channels/{fans.id}/settings"
    assert client.post(where, data={"csrf": client.csrf, "shutdown": "off"} | flags).status_code == 303
    settings = client.devices.get(fan.id).channels[0].settings
    assert (settings["force"], settings["record_inverted"], settings["default"]) == (True, True, "on")
    client.post(where, data={"csrf": client.csrf, "shutdown": "off", "default": "off", "flag": ["force"]})
    settings = client.devices.get(fan.id).channels[0].settings
    assert (settings["force"], settings["record_inverted"]) == (False, True)
    # A PWM channel starts at a duty cycle
    duty = {"csrf": client.csrf, "default": "duty", "default_duty": "25", "shutdown": "off"}
    client.post(f"/outputs/{fan.id}/channels/{fans.id}/settings", data=duty)
    assert client.devices.get(fan.id).channels[0].settings["default"] == 25.0
    for wrong, said in (
        ({"max_on": "a while"}, "A time is a number of seconds"),
        ({"min_on": "60", "max_on": "30"}, "The longest time on can&#39;t be shorter"),
        ({"default": "last"}, "default is one of off, on"),
        ({"after_max_on": ""}, "Choose what happens after the longest time on"),
        ({"after_max_on_rest": "a while"}, "The rest after the longest time on is a number of seconds"),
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
    for action in ("set", "hold", "override", "allow", "settings"):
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
    changed = api.patch(
        f"/channels/{channel.id}", json={"name": "Heater", "settings": {"max_on": 600, "after_max_on": "stay_off"}}
    )
    assert changed.status_code == 200 and daemon.reloaded[-1] == relay.id
    (shown,) = changed.json()["channels"]
    assert (shown["name"], shown["type"], shown["settings"]["max_on"]) == ("Heater", "on_off", 600.0)
    wrong = api.patch(f"/channels/{channel.id}", json={"settings": {"default": "last"}})
    assert (wrong.status_code, wrong.json()) == (400, {"error": "default is one of off, on, keep"})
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
        ("POST", f"/channels/{channel.id}/override", {"state": "off"}),
        ("DELETE", f"/channels/{channel.id}/override", None),
        ("POST", f"/channels/{channel.id}/allow", None),
        ("PATCH", f"/channels/{channel.id}", {"name": "Mine"}),
    ):
        assert monitor.ask(method, path, json=body).status_code == 403, path


def key_of_role(client, role_key):
    role = next(role for role in client.users.roles() if role.key == role_key)
    user = client.users.add(f"{role_key}-key", "another password", role.id)
    return client.users.add_api_key(user.id, "its key")[0]


def controlled(daemon, channel, **more):
    """A Function controls the channel, as the daemon says it."""
    wanted = {
        "state": "on",
        "amount": None,
        "source": "asked",
        "by": ["Humidity PID"],
        "waiting": "",
        "controlled": True,
        "controllers": ["Humidity PID"],
        "asking": ["Humidity PID"],
        "kept_off_by": [],
        "override": None,
        "held_back": False,
        "rests_until": None,
    }
    daemon.channel_states[channel.id]["wanted"] = wanted | more


def test_a_channel_a_function_controls_is_switched_with_an_override(client, daemon):
    relay, channel = running(client, daemon, pin="GPIO17")
    where, htmx = f"/outputs/{relay.id}/channels/{channel.id}", {"HX-Request": "1"}
    assert "Give back now" not in client.get(f"/outputs/{relay.id}").text
    controlled(
        daemon,
        channel,
        waiting="Heater stays off until its shortest time off is over",
        waiting_until="2026-12-25T10:00:00+00:00",
    )
    page = client.get(f"/outputs/{relay.id}").text
    assert "Controlled by Humidity PID. Manual override:" in page and "Asked for by Humidity PID" in page
    assert "Should be on. Heater stays off until its shortest time off is over (until <time datetime=" in page
    # Enter in a field presses a form's first button: that isn't On
    form = page.split(f'action="{where}/override"')[1].split("</form>")[0]
    assert form.index('<button type="submit" disabled hidden>') < form.index("<select") < form.index('value="on"')
    # No switch and no hold that wouldn't last
    assert f'action="{where}/set"' not in page and f'action="{where}/hold"' not in page
    for how_long, minutes, seconds in (
        ("hour", "", 3600.0),
        ("minutes", "1.5", 90.0),
        ("hour", "2", 120.0),
        ("given_back", "", None),
    ):
        form = {"csrf": client.csrf, "state": "off", "for": how_long, "minutes": minutes}
        assert client.post(f"{where}/override", data=form, headers=htmx).status_code == 200
        assert daemon.overridden[-1][1] == {
            "state": "off",
            "amount": None,
            "duration": seconds,
            "by": "the user kyle",
            "despite": [],
        }
    for wrong in ({"for": ""}, {"for": "minutes", "minutes": ""}, {"for": "minutes", "minutes": "nan"}):
        form = {"csrf": client.csrf, "state": "off"} | wrong
        assert "Say for how long" in client.post(f"{where}/override", data=form, headers=htmx).text
    assert len(daemon.overridden) == 4
    # Without the page's script: back to the page
    form = {"csrf": client.csrf, "state": "off", "for": "hour"}
    assert client.post(f"{where}/override", data=form).status_code == 303
    controlled(daemon, channel, override={"state": "off", "amount": None, "by": "the user kyle", "until": None})
    page = client.get(f"/outputs/{relay.id}").text
    assert "Manual: off until it's given back, then back to Humidity PID" in page
    assert "manual" in client.get("/outputs").text
    client.post(f"{where}/override", data={"csrf": client.csrf, "end": "1"}, headers=htmx)
    assert daemon.given_back[-1][0] == channel.id


def test_what_keeps_a_channel_off_is_said_and_asked_once_more(client, daemon):
    relay, channel = running(client, daemon, pin="GPIO17")
    where = f"/outputs/{relay.id}/channels/{channel.id}"
    empty = {"function": "tank", "name": "Tank <empty>", "why": "the level is 2 cm"}
    controlled(daemon, channel, state="off", source="keep_off", kept_off_by=[empty])
    assert "Kept off by Tank &lt;empty&gt;: the level is 2 cm" in client.get(f"/outputs/{relay.id}").text
    form = {"csrf": client.csrf, "state": "on", "for": "hour"}
    for headers, status in (({"HX-Request": "1"}, 200), ({}, 409)):
        asked = client.post(f"{where}/override", data=form, headers=headers)
        assert asked.status_code == status and "Switch it on anyway?" in asked.text
        # Not taken away by the part's own updates, before it's answered
        assert '<form class="notice" data-typed ' in asked.text
        assert 'name="despite" value="tank"' in asked.text and 'name="for" value="hour"' in asked.text
    assert not getattr(daemon, "overridden", [])
    client.post(f"{where}/override", data=form | {"despite": "tank"}, headers={"HX-Request": "1"})
    assert daemon.overridden[-1][1]["despite"] == ["tank"] and daemon.overridden[-1][1]["duration"] == 3600.0
    # Off needs no second question
    client.post(f"{where}/override", data=form | {"state": "off"}, headers={"HX-Request": "1"})
    assert daemon.overridden[-1][1]["state"] == "off"


def test_a_channel_off_since_its_longest_time_on(client, daemon):
    relay, channel = running(client, daemon, pin="GPIO17")
    where = f"/outputs/{relay.id}/channels/{channel.id}"
    controlled(daemon, channel, state="off", source="limit", held_back=True, rests_until="2026-12-20T09:00:00+00:00")
    assert "It rests until" in client.get(f"/outputs/{relay.id}").text
    controlled(daemon, channel, state="off", source="limit", held_back=True)
    page = client.get(f"/outputs/{relay.id}").text
    assert "It stays off until someone says that it can go on again." in page
    client.post(f"{where}/allow", data={"csrf": client.csrf}, headers={"HX-Request": "1"})
    assert daemon.allowed[-1][0] == channel.id
    daemon.refuse = DaemonDown()
    down = client.post(f"{where}/allow", data={"csrf": client.csrf}, headers={"HX-Request": "1"})
    assert "The daemon isn&#39;t running" in down.text


def test_the_apis_overrides(client, daemon, api):
    _, channel = running(client, daemon, pin="GPIO17")
    controlled(daemon, channel, override={"state": "on", "amount": None, "by": "kyle", "until": None})
    assert api.get(f"/channels/{channel.id}").json()["wanted"]["override"]["by"] == "kyle"
    body = {"state": "on", "duration": 60, "despite": ["tank"]}
    assert api.post(f"/channels/{channel.id}/override", json=body).status_code == 200
    assert daemon.overridden[-1][1] == body | {"amount": None, "by": "the user kyle, through the API"}
    assert api.ask("DELETE", f"/channels/{channel.id}/override").status_code == 200 and daemon.given_back
    assert api.ask("POST", f"/channels/{channel.id}/allow").status_code == 200 and daemon.allowed
    daemon.refuse = DaemonRefused("Relay is kept off by Tank empty (the level is 2 cm)", kept=True)
    assert api.post(f"/channels/{channel.id}/override", json={"state": "on"}).status_code == 409
