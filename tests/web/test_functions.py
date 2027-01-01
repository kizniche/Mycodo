"""The pages for Functions, and for the Actions of a Function or an Input: added, set up, ordered and run."""

import re

import pytest

from mycodo.services.devices import Incomplete
from mycodo.web.daemon import DaemonDown, DaemonRefused

from . import test_devices
from .test_devices import RUNNING, add, custom_role

# The pages' own fixtures: a browser logged in as the Admin, and the daemon as a test plays it
client, daemon = test_devices.client, test_devices.daemon

ID = "[0-9a-f-]{36}"


def words(html):
    """What a piece of a page says, without its tags."""
    return " ".join(re.sub("<[^>]+>", " ", html).split())


def add_function(client, module="run_actions", name=""):
    added = client.post("/functions/add", data={"csrf": client.csrf, "module": module})
    assert added.status_code == 303, added.text[:300]
    device = client.devices.get(added.headers["location"].split("/")[2].split("?")[0])
    return client.devices.update(device.id, name=name) if name else device


def add_output(client):
    added = client.post("/outputs/add", data={"csrf": client.csrf, "module": "gpio_on_off"})
    assert added.status_code == 303
    return client.devices.get(added.headers["location"].split("/")[2].split("?")[0])


def add_action(client, parent, module, kind="functions", **sent):
    """An Action added from the page of its device. Gives the Action and the address of its own page."""
    added = client.post(f"/{kind}/{parent.id}/actions/add", data={"csrf": client.csrf, "module": module} | sent)
    assert added.status_code == 303, words(added.text)[:300]
    path = added.headers["location"].split("?")[0]
    assert re.fullmatch(rf"/{kind}/{parent.id}/actions/{ID}", path) and added.headers["location"].endswith("?added=1")
    return client.devices.get(path.rsplit("/", 1)[1]), path


def action_form(client, **typed):
    """An Action's form as a browser sends it, with what a test typed into its options."""
    form = {"csrf": client.csrf, "log_level": "info"}
    for name, value in typed.items():
        if name in ("name", "no_wait", "activate", "list"):
            form[name] = value
        else:
            form |= {f"shown.{name}": "1", f"option.{name}": value}
    return form


def test_functions_have_their_list_their_pages_and_a_place_in_the_menu(client, daemon):
    page = client.get("/functions")
    assert page.status_code == 200 and "Nothing here yet" in page.text
    assert re.search(r'<a class="menu-item current" href="/functions" title="Functions">', page.text)
    # The modules there are for it, and none of another kind
    offered = client.get("/functions/add").text
    assert "Timer" in offered and "Run Actions" in offered and "Gauge" not in offered and "Log a line" not in offered
    timer = add_function(client, "timer")
    own = client.get(f"/functions/{timer.id}")
    assert own.status_code == 200 and "Functions</a> › Timer" in own.text
    # It runs when it has reason to, not every so many seconds: no period to set
    assert 'name="period"' not in own.text and 'name="option.every"' in own.text
    assert ">Measure now<" not in own.text and ">Inactive<" in own.text
    # On the overview with the other kinds, under its own heading
    add(client)
    overview = client.get("/devices").text
    assert f'href="/functions/{timer.id}"' in overview and "What it's doing" in overview
    assert "Newest values" in overview and "What it's doing" not in client.get("/inputs").text
    # An Input's page isn't a Function's, and the other way round
    assert client.get(f"/inputs/{timer.id}").status_code == 404

    saved = client.post(
        f"/functions/{timer.id}", data=action_form(client, name="Night air", every="600", first="after", missed="once")
    )
    assert saved.status_code == 303 and daemon.reloaded[-1] == timer.id
    assert client.post(f"/functions/{timer.id}/active", data={"csrf": client.csrf, "active": "on"}).status_code == 303
    # What it says it's doing, and what Mycodo says of how it's used, on its page and in the list
    daemon.states[timer.id] = RUNNING | {"doing": "Next at 22:10", "note": "Started over very often: slowed"}
    for address in (f"/functions/{timer.id}/state", f"/functions/{timer.id}/row", "/functions"):
        shown = client.get(address).text
        assert "Next at 22:10" in shown and "Started over very often: slowed" in shown, address
    # Why it can't know yet what it wants
    daemon.states[timer.id] = RUNNING | {"waiting": "no measurement yet"}
    assert "It can't know yet what it wants: no measurement yet" in client.get(f"/functions/{timer.id}/state").text
    assert "no measurement yet" in client.get(f"/functions/{timer.id}/row").text


def test_one_that_waits_for_the_right_time_says_so_with_the_button_for_it(client, daemon, database):
    timer = add_function(client, "timer", "Night air")
    client.devices.update(timer.id, options={"every": 600}, enabled=True)
    daemon.states[timer.id] = RUNNING | {"waiting": "the clock isn't right yet", "waits_for_clock": True}
    own, listed = client.get(f"/functions/{timer.id}"), client.get("/functions")
    for page, back in ((own, f"/functions/{timer.id}"), (listed, "/functions")):
        assert "Waiting until the clock is right" in page.text and ">The clock is right</button>" in page.text
        assert f'<input type="hidden" name="back" value="{back}">' in page.text
    assert "Its outputs are at their default state until it is." in own.text
    # Not said twice: the button is what there is to say
    assert "It can't know yet" not in own.text

    said = client.post("/clock/right", data={"csrf": client.csrf, "back": f"/functions/{timer.id}"})
    assert (said.status_code, said.headers["location"]) == (303, f"/functions/{timer.id}")
    assert daemon.asked_for == [("clock", "the user kyle")]
    # Back to a page of these, and nowhere else
    elsewhere = ("https://example.com/", "//example.com", "/functions/../logout", "/system", "")
    # Two strokes at the start are another computer's address to a browser, also with a name of ours after them
    as_ours = ("//devices", "//functions/abc", "///functions", "/functions//abc", "/functions/a/b", "/\\devices")
    for back in elsewhere + as_ours:
        assert client.post("/clock/right", data={"csrf": client.csrf, "back": back}).headers["location"] == "/devices"
    assert client.post("/clock/right", data={"csrf": client.csrf, "back": "/functions"}).headers["location"] == (
        "/functions"
    )
    assert client.post("/clock/right", data={"back": "/functions"}).status_code == 403
    # A daemon that isn't running has nothing waiting
    daemon.up = False
    assert client.post("/clock/right", data={"csrf": client.csrf, "back": "/functions"}).status_code == 303
    daemon.up = True

    # Saying so is running things: for a role that may. One that only looks gets no button.
    custom_role(client, database, "Looks", "view_settings", "edit_settings")
    assert ">The clock is right</button>" not in client.get(f"/functions/{timer.id}").text
    assert "Waiting until the clock is right" in client.get("/functions").text
    assert client.post("/clock/right", data={"csrf": client.csrf, "back": "/functions"}).status_code == 403
    assert len(daemon.asked_for) == 13


def test_an_action_is_added_inactive_set_up_and_then_activated(client, daemon):
    function, relay = add_function(client, name="Evening"), add_output(client)
    page = client.get(f"/functions/{function.id}").text
    assert '<section class="card" id="actions"' in page and "No Actions yet." in page
    # Every Action there is for a Function
    assert re.findall(r'<option value="(\w+)">', page.split('id="add-action"')[1].split("</select>")[0]) == [
        "activate",
        "log",
        "output",
        "ramp",
        "command",
        "message",
        "wait",
    ]
    assert "It isn't active when it's added: set it up, then activate it." in page

    action, path = add_action(client, function, "output")
    # Not active: it may not be set up right yet, and switching what it shouldn't can do harm
    assert not action.enabled and action.parent_id == function.id and daemon.reloaded[-1] == ("actions of", function.id)
    own = client.get(path + "?added=1")
    assert "The Action is added, and not active yet. Set it up below, then save and activate it." in own.text
    assert f'<a href="/functions/{function.id}#actions">Evening</a> › Output' in own.text
    assert ">Not active<" in own.text and "It's left out when the list runs." in own.text
    # It's saved as it is, or activated with it
    assert '<button type="submit" class="primary">Save</button>' in own.text.split("<main>")[1]
    assert '<button type="submit" name="activate" value="1" class="primary">Save and activate</button>' in own.text
    # A channel is chosen from those there are
    channel = relay.channels[0].id
    assert f'<option value="{channel}">{relay.name}</option>' in own.text and "Run now" not in own.text

    # Activating what isn't set up is refused, and what was typed is saved all the same
    early = client.post(path, data=action_form(client, name="Fan on", activate="1"))
    assert early.status_code == 400 and "Saved, and not activated: set what&#39;s marked below first." in early.text
    assert early.text.count("Needed before the Action can be activated") == 2
    kept = client.devices.get(action.id)
    assert (kept.name, kept.enabled) == ("Fan on", False)
    # What doesn't fit isn't saved
    wrong = client.post(
        path, data=action_form(client, name="Fan on", channel=channel, do="on", lasts="time", duration="x")
    )
    assert wrong.status_code == 400 and "Not saved: see what&#39;s marked below." in wrong.text
    assert client.devices.get(action.id).options["channel"] is None

    # Saved alone it stays as it was: not active
    typed = action_form(client, name="Fan on", channel=channel, do="on", lasts="time", duration="30", no_wait="1")
    saved = client.post(path, data=typed)
    assert (saved.status_code, saved.headers["location"]) == (303, path + "?saved=1")
    kept = client.devices.get(action.id)
    assert kept.options["channel"] == {"channel": channel} and kept.options["duration"] == 30 and kept.no_wait
    assert not kept.enabled and daemon.reloaded[-1] == action.id
    assert (
        "Saved. It isn&#39;t active yet: it&#39;s left out when the list runs."
        in client.get(saved.headers["location"]).text
    )
    # The box that wasn't ticked this time is taken as not ticked
    del typed["no_wait"]
    done = client.post(path, data=typed | {"activate": "1"})
    assert (done.status_code, done.headers["location"]) == (303, path + "?saved=active")
    kept = client.devices.get(action.id)
    assert kept.enabled and not kept.no_wait
    after = client.get(done.headers["location"]).text
    assert "Saved and activated." in after and "Save and activate" not in after
    assert '<button type="submit" class="primary">Save</button>' in after
    # Active, and its Function isn't: it runs once that is
    assert ">Active<" in after and "runs once Evening is active" in after and "Run now" not in after


def test_the_actions_of_a_device_are_listed_ordered_and_counted_on_its_page(client, daemon):
    function = add_function(client, name="Evening")
    first, _ = add_action(client, function, "wait")
    second, _ = add_action(client, function, "log")
    third, _ = add_action(client, function, "wait")
    client.devices.update(first.id, name="Let it run", options={"seconds": 5}, enabled=True)
    client.devices.update(second.id, name="Say so", options={"text": "Done"}, no_wait=True)
    here = f"/functions/{function.id}"

    def order():
        return re.findall(rf'<a href="{here}/actions/{ID}">([^<]+)</a>', client.get(here + "/actions").text)

    listed = client.get(here).text
    assert order() == ["Let it run", "Say so", "Wait"]
    # How many are left out when the list runs
    assert "2 of the Actions aren't active: they're left out when the list runs." in listed
    assert "the next one doesn't wait for it" in listed
    # The part asks again when any of them, or the device, has news
    part = re.search(r'id="actions-list" data-devices="([^"]+)" data-on="status"', listed).group(1).split()
    assert part == [function.id, first.id, second.id, third.id]
    # The part says so itself each time it's drawn: one added on another page is followed from then on
    late = client.devices.add("action", "wait", parent_id=function.id)
    drawn = client.get(here + "/actions").text
    whole = re.search(r'<div id="actions-list" data-devices="([^"]+)"[^>]* hx-swap="outerHTML">', drawn)
    assert whole.group(1).split() == [function.id, first.id, second.id, third.id, late.id]
    client.devices.delete(late.id)
    client.devices.update(third.id, options={"seconds": 1}, enabled=True)
    assert "1 of the Actions isn't active: it's left out when the list runs." in client.get(here).text
    client.devices.update(second.id, enabled=True)
    assert "left out when the list runs" not in client.get(here).text

    # Moved up and down: said as the one it comes after
    row = client.get(here + "/actions").text.split(f'id="action-{second.id}"')[1].split("</tr>")[0]
    assert 'name="after" value="" aria-label="Move Say so up"' in row
    assert f'name="after" value="{third.id}" aria-label="Move Say so down"' in row
    moved = client.post(f"{here}/actions/{second.id}/move", data={"csrf": client.csrf, "after": ""})
    assert (moved.status_code, moved.headers["location"]) == (303, f"{here}#action-{second.id}")
    assert order() == ["Say so", "Let it run", "Wait"]
    # The order isn't the Action's own setting: the daemon takes it up with the device
    assert daemon.reloaded[-1] == ("actions of", function.id)
    client.post(f"{here}/actions/{second.id}/move", data={"csrf": client.csrf, "after": third.id})
    assert order() == ["Let it run", "Wait", "Say so"]
    # The first can't go up and the last can't go down
    rows = client.get(here + "/actions").text
    assert re.search(r'aria-label="Move Let it run up"', rows) and re.search(
        r'name="after" value="" disabled aria-label="Move Let it run up"', rows
    )
    assert re.search(r'name="after" value="" disabled aria-label="Move Say so down"', rows)
    assert client.post(f"{here}/actions/{second.id}/move", data={"after": ""}).status_code == 403

    # How each is doing, with what its last run said
    client.devices.update(function.id, enabled=True)
    daemon.states[function.id] = RUNNING
    daemon.states[first.id] = RUNNING | {"doing": "Waited 5 s", "last_run_at": "2026-12-27T10:00:05+00:00"}
    daemon.states[second.id] = RUNNING | {"state": "error", "message": "It couldn't be set up"}
    rows = client.get(here + "/actions").text
    assert "Waited 5 s" in rows and "It couldn&#39;t be set up" in rows and ">Not running<" in rows
    assert rows.count("Run now") == 3 and ">Run them now</button>" in rows
    own = client.get(f"{here}/actions/{first.id}/state").text
    assert "Its last run: Waited 5 s" in own and 'datetime="2026-12-27T10:00:05+00:00"' in own

    # What happens when they're asked for while they still run
    assert '<option value="skip" selected>' in client.get(here).text
    again = client.post(here + "/actions/again", data={"csrf": client.csrf, "again": "start_over"})
    assert again.status_code == 303 and client.devices.get(function.id).actions_again == "start_over"
    # That one is the device's own setting, taken up as any other of its settings
    assert daemon.reloaded[-1] == function.id
    assert '<option value="start_over" selected>' in client.get(here).text
    wrong = client.post(here + "/actions/again", data={"csrf": client.csrf, "again": "twice"})
    assert wrong.status_code == 400 and "Not saved." in wrong.text

    # Deleted from its own page, and the daemon is told through its device
    gone = client.post(f"{here}/actions/{third.id}/delete", data={"csrf": client.csrf})
    assert (gone.status_code, gone.headers["location"]) == (303, f"{here}?deleted=1#actions")
    assert order() == ["Let it run", "Say so"] and daemon.reloaded[-1] == ("actions of", function.id)
    assert "The Action is deleted." in client.get(f"{here}?deleted=1").text
    for address in (f"{here}/actions/{third.id}", f"{here}/actions/{function.id}", f"{here}/actions/nothing"):
        assert client.get(address).status_code == 404
    # A part of a page that shows one that's gone says so, and doesn't ask again
    for part in ("state", "log"):
        answer = client.get(f"{here}/actions/{third.id}/{part}")
        assert answer.status_code == 200 and answer.headers["HX-Reswap"] == "outerHTML"


def test_actions_belong_to_the_device_whose_page_they_are_on(client, daemon):
    function, other = add_function(client, name="Evening"), add_function(client, name="Morning")
    gauge, relay = add(client), add_output(client)
    action, path = add_action(client, function, "wait")
    # Through another device's address there's no such Action
    theirs = f"/functions/{other.id}/actions/{action.id}"
    assert client.get(theirs).status_code == 404
    for address in ("", "/active", "/move", "/run", "/delete", "/form"):
        assert client.post(theirs + address, data={"csrf": client.csrf, "active": "on"}).status_code == 404
    assert not client.devices.get(action.id).enabled
    # Nor as a device with a page of its own
    assert client.get(f"/functions/{action.id}").status_code == 404

    # An Input has Actions too, run with each measurement that's stored
    assert (
        "They run in order, each after the one before it, with every measurement"
        in client.get(f"/inputs/{gauge.id}").text
    )
    told, where = add_action(client, gauge, "log", kind="inputs")
    assert told.parent_id == gauge.id and client.get(where).status_code == 200
    assert f'<a href="/inputs/{gauge.id}#actions">Gauge</a>' in client.get(where).text
    # An Output has none: no list on its page, and nothing to add one with
    assert 'id="actions"' not in client.get(f"/outputs/{relay.id}").text
    assert client.post(f"/outputs/{relay.id}/actions/add", data={"csrf": client.csrf, "module": "log"}).status_code in (
        404,
        405,
    )
    # What can't be added says why, on the page it was added from
    wrong = client.post(f"/functions/{function.id}/actions/add", data={"csrf": client.csrf, "module": "nothing"})
    assert wrong.status_code == 400 and "Choose which Action to add." in wrong.text
    assert client.post(f"/functions/{function.id}/actions/add", data={"module": "log"}).status_code == 403


def test_an_action_and_a_list_are_run_now_without_being_waited_for(client, daemon):
    function = add_function(client, name="Evening")
    action, path = add_action(client, function, "wait")
    client.devices.update(action.id, name="Let it run", options={"seconds": 3600}, enabled=True)
    client.devices.update(function.id, enabled=True)
    daemon.states[function.id] = daemon.states[action.id] = RUNNING
    here = f"/functions/{function.id}"

    ran = client.post(path + "/run", data={"csrf": client.csrf})
    assert ran.status_code == 200 and "Let it run is started. What it did is in the log of Evening." in ran.text
    assert daemon.asked_for == [("action", action.id, "the user kyle")]
    whole = client.post(here + "/actions/run", data={"csrf": client.csrf, "list": ""})
    assert "Started. What each Action did is in the log." in whole.text
    assert daemon.asked_for[-1] == ("list", function.id, "", "the user kyle")
    # Still running: said, not an error of the page's
    daemon.starts = False
    assert "Not started: they still run." in client.post(here + "/actions/run", data={"csrf": client.csrf}).text
    # What the daemon refuses is said as it says it
    daemon.refuse = DaemonRefused("Evening isn't running, so its Actions aren't run")
    refused = client.post(path + "/run", data={"csrf": client.csrf})
    assert refused.status_code == 200 and "Evening isn&#39;t running, so its Actions aren&#39;t run" in refused.text
    daemon.refuse = DaemonDown()
    assert (
        "The daemon isn&#39;t running, so nothing can be run."
        in client.post(path + "/run", data={"csrf": client.csrf}).text
    )
    assert client.post(path + "/run", data={}).status_code == 403


OTHERS = "Morning uses this output too. It&#39;s on while either of them wants it. To let one decide, set an order"


def test_an_output_another_function_uses_is_said_where_its_chosen(client, daemon):
    evening, morning = add_function(client, name="Evening"), add_function(client, name="Morning")
    relay = add_output(client)
    channel = relay.channels[0].id
    mine, path = add_action(client, evening, "output")
    theirs, _ = add_action(client, morning, "output")
    # Nobody else has it yet
    chosen = client.post(path + "/form", data=action_form(client, channel=channel))
    assert chosen.status_code == 200 and "uses this output too" not in chosen.text
    client.devices.update(theirs.id, options={"channel": {"channel": channel}, "do": "on", "lasts": "until"})
    # As soon as it's picked, before anything is saved: the form is drawn again for it
    assert 'name="option.channel" hx-post="' + path + '/form"' in client.get(path).text
    chosen = client.post(path + "/form", data=action_form(client, channel=channel))
    assert OTHERS in chosen.text and "on the output&#39;s page." in chosen.text
    assert "uses this output too" not in client.get(path).text
    client.devices.update(mine.id, options={"channel": {"channel": channel}, "do": "on", "lasts": "until"})
    assert OTHERS in client.get(path).text
    # Its own Function doesn't count as another, with a second Action of it either
    again, second = add_action(client, evening, "output")
    client.devices.update(again.id, options={"channel": {"channel": channel}, "do": "off"})
    assert client.get(second).text.count("uses this output too") == 1 and "Evening uses" not in client.get(second).text

    # With an order on the output's page, it says who decides
    client.devices.update_channel(channel, settings={"order": [morning.id]})
    assert "Morning uses this output too. Morning decides for it while it works, by the order" in client.get(path).text
    client.devices.update_channel(channel, settings={"order": [evening.id, morning.id]})
    assert "Morning uses this output too. This Function decides for it while it works" in client.get(path).text
    # One that's in the order and doesn't use the output any more decides nothing
    idle = add_function(client, name="Idle")
    client.devices.update_channel(channel, settings={"order": [idle.id, morning.id, evening.id]})
    assert "Morning uses this output too. Morning decides for it while it works" in client.get(path).text
    # Three of them
    night = add_function(client, name="Night")
    third, _ = add_action(client, night, "output")
    client.devices.update(third.id, options={"channel": {"channel": channel}, "do": "on", "lasts": "until"})
    client.devices.update_channel(channel, settings={"order": []})
    said = client.get(path).text
    assert "Morning and Night use this output too. It&#39;s on while any of them wants it." in said

    # What a Function uses is on its page, with whom it shares each output
    uses = words(client.get(f"/functions/{evening.id}").text.split('id="uses"')[1].split("</details>")[0])
    assert "Uses (2)" in uses
    assert f"{relay.name} Output Shared with Morning , Night Channel Output Action" in uses
    # An Input's Action switches once, and shares nothing
    gauge = add(client)
    told, where = add_action(client, gauge, "output", kind="inputs")
    client.devices.update(told.id, options={"channel": {"channel": channel}, "do": "on", "lasts": "until"})
    assert "uses this output too" not in client.get(where).text
    its = words(client.get(f"/inputs/{gauge.id}").text)
    assert "Shared with" not in its and "Uses (1)" in its


PUMP = """
from mycodo.module import Output

MODULE = {
    "kind": "output",
    "id": "pump",
    "name": "Pump",
    "channels": [{"channel": 0, "type": "on_off"}],
    "commands": [
        {"id": "prime", "label": "Prime", "help": "Fills the tube."},
        {
            "id": "dose",
            "label": "Give a dose",
            "confirm": "The tube is in the tank",
            "fields": [
                {"id": "volume", "type": "number", "label": "Volume", "unit": "ml", "required": True},
                {"id": "slowly", "type": "boolean", "label": "Slowly", "default": False},
            ],
        },
    ],
}


class Pump(Output):
    def set(self, channel, state=None, amount=None, duration=None):
        pass

    def prime(self):
        return "Primed"

    def dose(self, volume, slowly):
        return "Gave it"
"""


def test_a_rule_that_keeps_an_output_off_or_only_looks_at_it_isnt_one_that_wants_it_on(client, daemon):
    evening, dry = add_function(client, name="Evening"), add_function(client, "rule", name="Dry")
    watches, both = add_function(client, "rule", name="Watches"), add_function(client, "rule", name="Both")
    relay = add_output(client)
    channel = {"channel": relay.channels[0].id}
    mine, path = add_action(client, evening, "output")
    client.devices.update(mine.id, options={"channel": channel, "do": "on", "lasts": "until"})
    while_on = [{"about": "output", "output": channel, "switched": "on"}]
    in_error = {"about": "device", "device": {"device": relay.id}, "doing": "error"}
    client.devices.update(watches.id, options={"conditions": [*while_on, in_error]})
    # Nobody shares it with one that only looks at it, and there's nothing to put in an order
    assert "this output" not in client.get(path).text
    assert "use this output" not in client.get(f"/functions/{watches.id}").text
    assert "/order" not in client.get(f"/outputs/{relay.id}").text
    client.devices.update(
        dry.id, options={"conditions": [in_error], "outputs": [{"output": channel, "how": "keep_off"}]}
    )
    assert "Dry can keep this output off." in client.get(path).text and "uses this" not in client.get(path).text
    assert (
        "Evening uses this output too, and can&#39;t have it on meanwhile." in client.get(f"/functions/{dry.id}").text
    )
    assert "/order" not in client.get(f"/outputs/{relay.id}").text
    # With "on" it's one that asks for it
    client.devices.update(both.id, options={"conditions": [in_error], "outputs": [{"output": channel, "how": "on"}]})
    said = client.get(path).text
    assert "Both uses this output too. It&#39;s on while either of them wants it." in said
    assert "Dry can keep this output off." in said
    assert "/order" in client.get(f"/outputs/{relay.id}").text
    ordered = client.get(f"/outputs/{relay.id}").text.split("/order")[1].split("</form>")[0]
    assert "Both" in ordered and "Dry" not in ordered and "Watches" not in ordered


def test_the_page_of_a_rule(client, daemon):
    rule = add_function(client, "rule", name="Freezer")
    page = client.get(f"/functions/{rule.id}").text
    for text in ("All of the conditions are met", "Add condition", "Outputs while it&#39;s so", "When it begins"):
        assert text in page
    # It needs a condition before it can be activated
    with pytest.raises(Incomplete):
        client.devices.update(rule.id, enabled=True)


def test_a_devices_commands_run_from_its_page(client, daemon, database, write_module):
    client.registry.add_file(write_module(PUMP, "pump.py"), "builtin")
    assert client.registry.problems == {}
    pump = client.devices.add("output", "pump", name="Dosing pump")
    here = f"/outputs/{pump.id}"
    page = client.get(here).text
    # While it isn't active they're folded away below its settings, with what they do, and can't be pressed
    card = page.split('<details class="card fold" id="commands">')[1].split("</details>")[0]
    assert "Activate it to use them." in card and card.count("<fieldset disabled>") == 2
    assert "Fills the tube." in card and page.index('id="settings"') < page.index('id="commands"')
    client.devices.update(pump.id, enabled=True)
    daemon.states[pump.id] = RUNNING
    card = client.get(here).text.split('id="commands"')[1].split("</section>")[0]
    assert (
        "Fills the tube." in card
        and "<fieldset disabled>" not in card
        and ">Prime</button>" in card
        and ">Give a dose</button>" in card
    )
    # A command's fields, and what's asked before it runs
    assert 'name="option.volume"' in card and 'name="option.slowly"' in card
    assert '<input type="checkbox" name="sure" value="1" required> The tube is in the tank' in card
    # A Function's too
    function = add_function(client, name="Evening")
    assert ">Run</button>" in client.get(f"/functions/{function.id}").text.split('id="commands"')[1]

    daemon.says = "Primed"
    ran = client.post(here + "/commands/prime", data={"csrf": client.csrf})
    assert ran.status_code == 200 and '<p class="note" role="status">Primed</p>' in ran.text
    assert daemon.asked_for == [("command", pump.id, "prime", {}, "the user kyle")]
    # Not without the box that's asked for
    unsure = client.post(here + "/commands/dose", data={"csrf": client.csrf, "shown.volume": "1", "option.volume": "5"})
    assert "Tick the box first: it&#39;s asked before this runs." in unsure.text and len(daemon.asked_for) == 1
    dose = {"csrf": client.csrf, "sure": "1", "shown.volume": "1", "option.volume": "5", "shown.slowly": "1"}
    assert client.post(here + "/commands/dose", data=dose).status_code == 200
    assert daemon.asked_for[-1] == ("command", pump.id, "dose", {"volume": 5.0, "slowly": False}, "the user kyle")
    # What's wrong with a field is said by the field's name
    daemon.refuse = DaemonRefused("Some fields aren't right", errors={"volume": "This is needed"})
    wrong = client.post(here + "/commands/dose", data=dose | {"option.volume": ""})
    assert "Some fields aren&#39;t right" in wrong.text and "Volume: This is needed" in wrong.text
    daemon.refuse = DaemonRefused("The pump is stuck")
    assert "The pump is stuck" in client.post(here + "/commands/prime", data={"csrf": client.csrf}).text
    daemon.refuse = DaemonDown()
    assert "The daemon isn&#39;t running" in client.post(here + "/commands/prime", data={"csrf": client.csrf}).text
    assert client.post(here + "/commands/flush", data={"csrf": client.csrf}).status_code == 404
    assert client.post(here + "/commands/prime", data={}).status_code == 403

    # Running one needs the permission to run devices: without it there's no card either
    custom_role(client, database, "Sets", "view_settings", "edit_settings")
    assert 'id="commands"' not in client.get(here).text
    assert client.post(here + "/commands/prime", data={"csrf": client.csrf}).status_code == 403
    assert len(daemon.asked_for) == 2


def test_an_action_that_runs_a_command_offers_the_ones_its_device_has(client, daemon, write_module):
    client.registry.add_file(write_module(PUMP, "pump.py"), "builtin")
    pump, gauge = client.devices.add("output", "pump", name="Dosing pump"), add(client)
    function = add_function(client, name="Evening")
    action, path = add_action(client, function, "command")
    own = client.get(path).text
    # Every device there is, with what kind it is. Not the Action itself, which isn't one to choose.
    for device, called in ((pump, "Dosing pump · Output"), (gauge, "Gauge · Input"), (function, "Evening · Function")):
        assert f'<option value="{device.id}">{called}</option>' in own
    assert f'<option value="{action.id}"' not in own
    assert "Choose the device first." in own
    # Once it's chosen, its commands: the form is drawn again for it
    assert f'name="option.device" hx-post="{path}/form"' in own
    drawn = client.post(path + "/form", data=action_form(client, device=pump.id)).text
    assert '<option value="prime">Prime</option>' in drawn and '<option value="dose">Give a dose</option>' in drawn
    assert "Measure now" in client.post(path + "/form", data=action_form(client, device=gauge.id)).text
    assert (
        "This device has no commands."
        in client.post(path + "/form", data=action_form(client, device=add_output(client).id)).text
    )
    # One of another device isn't saved
    wrong = client.post(path, data=action_form(client, name="Dose", device=gauge.id, command="prime", fields=""))
    assert wrong.status_code == 400 and "Gauge has no such command. It has: measure" in wrong.text
    saved = client.post(
        path, data=action_form(client, name="Dose", device=pump.id, command="dose", fields='{"volume": 5}')
    )
    assert saved.status_code == 303
    kept = client.devices.get(action.id).options
    assert (kept["device"], kept["command"]) == ({"device": pump.id}, "dose")
    assert '<option value="dose" selected>Give a dose</option>' in client.get(path).text
    # What it uses is on its Function's page
    uses = words(client.get(f"/functions/{function.id}").text.split('id="uses"')[1].split("</details>")[0])
    assert "Dosing pump Output Device Dose Action" in uses


def test_saving_what_chooses_a_device_to_run_needs_the_permission_to_run_devices(client, daemon, database):
    function, gauge = add_function(client, name="Evening"), add(client)
    stop, stop_at = add_action(client, function, "activate")
    wait, wait_at = add_action(client, function, "wait")
    client.devices.update(function.id, enabled=True)

    # A role that may change settings and not run devices: what it saved would run one in its place
    custom_role(client, database, "Sets", "view_settings", "edit_settings")
    stops = action_form(client, name="Stop it", device=gauge.id, do="deactivate")
    refused = client.post(stop_at, data=stops)
    assert refused.status_code == 403 and "needs the permission to run devices" in refused.text
    assert client.devices.get(stop.id).options["device"] is None
    own = client.get(stop_at).text
    assert "Saving it needs the permission to run devices, which your role hasn't." in own
    form = own.split('id="settings"')[1].split("</form>")[0]
    assert "<fieldset disabled>" in form and ">Save</button>" not in form
    # An Action that chooses none is its to save. Activating isn't, nor running.
    waits = action_form(client, name="A while", seconds="5")
    assert client.post(wait_at, data=waits).status_code == 303
    assert client.devices.get(wait.id).name == "A while"
    page = client.get(wait_at).text
    assert ">Save</button>" in page and "Save and activate" not in page and ">Activate</button>" not in page
    assert client.post(wait_at, data=waits | {"activate": "1"}).status_code == 403
    assert client.post(wait_at + "/active", data={"csrf": client.csrf, "active": "on"}).status_code == 403
    assert client.post(wait_at + "/run", data={"csrf": client.csrf}).status_code == 403
    assert client.post(f"/functions/{function.id}/actions/run", data={"csrf": client.csrf}).status_code == 403
    assert not client.devices.get(wait.id).enabled and "asked_for" not in daemon.__dict__
    listed = client.get(f"/functions/{function.id}").text
    assert "Run now" not in listed and "Run them now" not in listed and ">Activate</button>" not in listed
    # It adds, orders and deletes
    assert client.post(wait_at + "/move", data={"csrf": client.csrf, "after": ""}).status_code == 303
    # A Function whose own options choose a device: none of its settings is this role's to save, also what
    # its Actions do when they're asked for again
    regulator = client.devices.add("function", "test_regulator", name="Regulator")
    again = {"csrf": client.csrf, "again": "start_over"}
    assert client.post(f"/functions/{regulator.id}/actions/again", data=again).status_code == 403
    assert client.devices.get(regulator.id).actions_again == "skip"
    assert 'id="actions-again"' not in client.get(f"/functions/{regulator.id}").text
    assert 'id="add-action"' in client.get(f"/functions/{regulator.id}").text
    assert client.post(f"/functions/{function.id}/actions/again", data=again).status_code == 303

    # One that may run devices and not change settings activates and runs, and changes nothing
    custom_role(client, database, "Runs", "view_settings", "edit_controllers")
    assert client.post(wait_at + "/active", data={"csrf": client.csrf, "active": "on"}).status_code == 303
    assert client.devices.get(wait.id).enabled
    assert client.post(wait_at + "/run", data={"csrf": client.csrf}).status_code == 200
    for address, sent in ((wait_at, waits), (wait_at + "/move", {"after": ""}), (wait_at + "/delete", {})):
        assert client.post(address, data={"csrf": client.csrf} | sent).status_code == 403
    assert (
        client.post(f"/functions/{function.id}/actions/add", data={"csrf": client.csrf, "module": "log"}).status_code
        == 403
    )
    assert (
        client.post(f"/functions/{function.id}/actions/again", data={"csrf": client.csrf, "again": "skip"}).status_code
        == 403
    )

    # With both, it's saved
    custom_role(client, database, "Both", "view_settings", "edit_settings", "edit_controllers")
    again["csrf"] = client.csrf
    assert client.post(f"/functions/{regulator.id}/actions/again", data=again).status_code == 303
    assert 'id="actions-again"' in client.get(f"/functions/{regulator.id}").text
    assert client.post(stop_at, data=stops | {"csrf": client.csrf, "activate": "1"}).status_code == 303
    kept = client.devices.get(stop.id)
    assert kept.options["device"] == {"device": gauge.id} and kept.enabled

    # One that sees nothing of settings sees none of it
    custom_role(client, database, "Blind", "edit_controllers")
    for address in (stop_at, stop_at + "/state", f"/functions/{function.id}/actions"):
        assert client.get(address).status_code == 403


def test_what_a_function_is_and_does_is_said_before_its_settings(client, daemon):
    """Someone who adds one to find out what it is finds out: on the page it's added from, and on its own."""
    assert "A Function makes things happen by itself" in client.get("/functions").text
    adding = client.get("/functions/add").text
    assert "A Function makes things happen by itself" in adding and "By itself this switches nothing." in adding
    run = add_function(client, "run_program")
    here = f"/functions/{run.id}"
    page = client.get(here).text
    about = page.split('<section class="card" id="about">')[1].split("</details>")[0]
    assert "A program is a list of steps that you make under Methods" in about and "To set it up:" in about
    # What it does is there to read. The rest doesn't push its settings down
    first, rest = about.split('<details class="guide">')
    assert "Starts a program and takes it through its steps" in first and "To set it up:" in rest
    assert page.index('id="about"') < page.index('id="state"') < page.index('id="settings"')
    # What there's nothing to say of yet isn't there: its values, before it ever ran
    assert "no value yet" not in page and "It does nothing until it's activated." in page
    # What it records and what its period is, in its own words
    assert "The day of the whole program, from 1." in page and "How often it records the day" in page
    # What each Action does, before one is added. How a list runs isn't asked while there's none.
    assert "What each Action does" in page and "while they still run" not in page
    # With no program to pick, the way to make one
    assert 'href="/methods/add?type=program">Make one first</a>' in page and "Choose a program" in page
    timer = add_function(client, "timer")
    daemon.states[timer.id] = RUNNING
    client.devices.update(timer.id, options={"every": 600}, enabled=True)
    active = client.get(f"/functions/{timer.id}").text
    assert '<details class="card fold" id="about">' in active and "It does nothing until" not in active


def test_a_device_is_saved_and_activated_with_one_button(client, daemon, database):
    timer = add_function(client, "timer")
    here = f"/functions/{timer.id}"
    assert 'name="activate"' in client.get(here).text
    typed = {"name": "Pump", "every": "", "first": "after", "missed": "once", "activate": "1"}
    # What's needed isn't there: what was typed is kept, and it isn't activated
    short = client.post(here, data=action_form(client, **typed))
    assert short.status_code == 400 and "Saved, and not activated: set what" in short.text
    assert "Needed before the device can be activated" in short.text
    assert client.devices.get(timer.id).name == "Pump" and not client.devices.get(timer.id).enabled
    done = client.post(here, data=action_form(client, **(typed | {"every": "600"})))
    assert done.status_code == 303 and done.headers["location"] == f"{here}?saved=active"
    assert client.devices.get(timer.id).enabled and daemon.reloaded[-1] == timer.id
    active = client.get(done.headers["location"]).text
    assert "Saved and activated." in active and 'name="activate"' not in active
    # Not by a role that may set devices up and not run them, whatever its browser sends
    client.devices.update(timer.id, enabled=False)
    custom_role(client, database, "Sets", "view_settings", "edit_settings")
    assert 'name="activate"' not in client.get(here).text
    assert client.post(here, data=action_form(client, **(typed | {"every": "60"}))).status_code == 403
    kept = client.devices.get(timer.id)
    assert kept.options["every"] == 600 and not kept.enabled


def test_times_are_added_and_set_up_on_the_page_of_at_set_times(client, daemon):
    lights = add_function(client, "at_time")
    here = f"/functions/{lights.id}"

    def sent(**typed):
        """The form with these in the empty item at the end of the list."""
        form = action_form(client, name="Lights", missed="300", times="") | {"option.days": ["monday"]}
        form |= {"shown.days": "1", "option.times.0.id": ""}
        for name, value in typed.items():
            form |= {f"shown.times.0.{name}": "1", f"option.times.0.{name}": value}
        return form

    # A time of day is chosen: the field for it comes up
    assert 'name="option.times.0.time"' not in client.get(here).text
    drawn = client.post(f"{here}/form", data=sent(at="time"), headers={"HX-Request": "true"}).text
    assert 'name="option.times.0.time"' in drawn and 'name="option.times.1.at"' not in drawn
    drawn = client.post(f"{here}/form", data=sent(at="time") | {"add.times": "1"}, headers={"HX-Request": "true"}).text
    assert 'name="option.times.0.time"' in drawn and 'name="option.times.1.at"' in drawn and "Time 2" in drawn
    # Without it, what's missing is said, and what was chosen is kept
    short = client.post(here, data=sent(at="time", time="", activate="1") | {"activate": "1"})
    assert short.status_code == 400 and "Needed before the device can be activated" in short.text
    assert [one["at"] for one in client.devices.get(lights.id).options["times"]] == ["time"]
    client.devices.update(lights.id, options={"times": []})
    done = client.post(here, data=sent(at="time", time="18:00") | {"activate": "1"})
    assert done.status_code == 303, words(done.text)[:300]
    (kept,) = client.devices.get(lights.id).options["times"]
    assert (kept["at"], kept["time"]) == ("time", "18:00:00")
    # A sunset comes up with its usual settings. Emptied again it's no item, though those are filled in
    drawn = client.post(f"{here}/form", data=sent(at="sunset"), headers={"HX-Request": "true"}).text
    assert re.search(r'name="option.times.0.minutes"[^>]*value="0"', drawn)
    usual = {"latitude": "", "longitude": "", "minutes": "0", "days": "0", "zenith": "normal"}
    drawn = client.post(f"{here}/form", data=sent(at="", **usual), headers={"HX-Request": "true"}).text
    assert 'name="option.times.0.at"' in drawn and 'name="option.times.1.at"' not in drawn


def test_a_pids_page_offers_what_goes_with_its_output(client):
    pid = add_function(client, "pid", "Heat")
    page = client.get(f"/functions/{pid.id}").text
    # Its commands that are seldom needed are folded away, and the method isn't begun again without one
    card = page.split('id="commands"')[1]
    first, more = card.split('<details class="advanced">')[:2]
    assert "Set the setpoint" in first and "Convert gains" not in first and "Convert gains" in more
    assert "Start over" not in card
    assert 'name="option.raise_least"' not in page and 'name="option.raise_amount"' not in page


def test_a_number_that_isnt_one_comes_back_with_whats_wrong(client):
    follow = add_function(client, "follow")
    for typed in ("inf", "-inf", "nan", "1e400"):
        form = action_form(client, name="Fan", without="percent", without_percent=typed)
        said = client.post(f"/functions/{follow.id}", data=form)
        assert said.status_code == 400 and 'class="field invalid"' in said.text, typed


def test_a_device_is_found_by_its_id_alone_as_a_message_has_it(client):
    for kind, module in (("function", "run_program"), ("input", "htu21d")):
        one = client.devices.add(kind, module)
        page = client.get(f"/devices/{one.id}")
        assert page.status_code == 303 and page.headers["location"] == f"/{kind}s/{one.id}"
        assert client.get(page.headers["location"]).status_code == 200
    assert client.get("/devices/nothing").status_code == 404
    # One who isn't logged in gets there after the login
    client.cookies.clear()
    assert client.get(f"/devices/{one.id}").headers["location"] == f"/login?next=%2Fdevices%2F{one.id}"


def test_deleting_what_a_rule_looks_at_says_that_an_output_isnt_kept_off_any_more(client, daemon):
    rule, relay, level = add_function(client, "rule", name="Dry"), add_output(client), add_output(client)
    client.devices.update(level.id, name="Level")
    in_error = {"about": "device", "device": {"device": level.id}, "doing": "error"}
    kept = {"output": {"channel": relay.channels[0].id}, "how": "keep_off"}
    client.devices.update(rule.id, options={"conditions": [in_error], "outputs": [kept]})
    said = f"Dry then can't keep these off any more: {relay.name}"
    # One that isn't active keeps nothing off
    assert said not in client.get(f"/outputs/{level.id}/delete").text
    client.devices.update(rule.id, enabled=True)
    page = client.get(f"/outputs/{level.id}/delete").text
    assert said in page and "(Conditions)" in page
    # The output itself can't be on without being there
    assert "any more: " not in client.get(f"/outputs/{relay.id}/delete").text
