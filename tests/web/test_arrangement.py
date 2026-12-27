"""The overview and each kind's list: one arrangement, shown and changed from any of them."""

import re
from urllib.parse import parse_qs, urlsplit

from . import test_devices
from .test_api import Api
from .test_devices import add, as_role

# The pages' own fixtures: a browser logged in as the Admin, and the daemon as a test plays it
client, daemon = test_devices.client, test_devices.daemon

ID = "[0-9a-f-]{36}"


def add_output(client, group=""):
    added = client.post("/outputs/add", data={"csrf": client.csrf, "module": "gpio_on_off", "group": group})
    assert added.status_code == 303
    return client.devices.get(added.headers["location"].split("/")[2].split("?")[0])


def shown(client, page="devices", **params):
    """A page as it shows the arrangement: each group's name with "#", and the devices' names, in their order."""
    text = client.get(f"/{page}", params=params).text
    found = re.findall(
        rf'class="group-name">([^<]+)<|<h2>(Ungrouped)</h2>|<a href="/(?:in|out)puts/{ID}">([^<]+)</a>', text
    )
    return [("# " + (group or loose)) if group or loose else device for group, loose, device in found]


def words(html):
    """What a piece of a page says, without its tags."""
    return " ".join(re.sub("<[^>]+>", " ", html).split())


class Said(dict):
    """What an address says was done. Compared without its time and signature, which a test doesn't know."""

    __hash__ = None

    def __eq__(self, other):
        return {name: value for name, value in self.items() if name not in ("at", "sig")} == other


def change(client, path, back="devices", **sent):
    """A change to the arrangement as a page's form sends it. Gives where the browser is sent to."""
    answer = client.post(path, data={"csrf": client.csrf, "back": back} | sent)
    assert answer.status_code == 303, answer.text[:300]
    where = urlsplit(answer.headers["location"])
    said = {name: values[0] for name, values in parse_qs(where.query, keep_blank_values=True).items()}
    assert said["at"].isdecimal() and re.fullmatch("[0-9a-f]{32}", said["sig"])
    return where.path, Said(said)


def test_the_overview_and_each_kinds_list_show_the_one_arrangement(client, daemon):
    gauge, load = add(client), add(client, "system_cpu_load")
    relay = add_output(client)
    # The overview is in the menu, and has everything: what's in no group, each kind under its name
    page = client.get("/devices")
    assert page.status_code == 200 and 'href="/devices"' in client.get("/inputs").text
    assert shown(client) == ["# Ungrouped", "Gauge", "CPU load", "GPIO pin: on and off"]
    assert re.search(
        r'<h3 class="kind-head"><a href="/inputs">Inputs</a></h3>.*<a href="/outputs">Outputs</a>', page.text, re.S
    )
    assert 'href="/inputs/add">Add Input</a>' in page.text and 'href="/outputs/add">Add Output</a>' in page.text
    for name in ("Tent", "Drying room"):
        assert change(client, "/devices/groups/new", name=name)[0] == "/devices"
    tent, room = client.devices.groups()
    # A device is put in a group from any of the pages, and the browser goes back to the page it was done on
    where, said = change(client, f"/devices/{load.id}/move", back="inputs", group=tent.id)
    assert where == "/inputs" and said == {"arrange": "1", "moved": load.id, "from_group": "", "from_after": gauge.id}
    change(client, f"/devices/{relay.id}/move", back="outputs", group=tent.id)
    assert shown(client) == ["# Ungrouped", "Gauge", "# Tent", "CPU load", "GPIO pin: on and off", "# Drying room"]
    # A kind's list is the overview without the other kinds, and without the groups that have none of
    # its kind: it doesn't say "nothing in this group" of one that has something. What's in no group is
    # only there when something is in it.
    assert shown(client, "inputs") == ["# Ungrouped", "Gauge", "# Tent", "CPU load"]
    assert shown(client, "outputs") == ["# Tent", "GPIO pin: on and off"]
    assert "Nothing in this group." not in client.get("/outputs").text
    # The overview has a group with nothing in it, and says so
    assert "Nothing in this group." in client.get("/devices").text
    # While arranging, every group is on a kind's list, to put something in
    assert "Drying room" in client.get("/outputs", params={"arrange": "1"}).text
    # The overview opens with its groups folded to a line that says how many are in each, and how many
    # of them are in error. A kind's list opens with them open.
    client.devices.update(load.id, enabled=True)
    daemon.states[load.id] = {"state": "error", "message": "No answer", "errors": 3}
    overview = client.get("/devices").text
    assert re.search(r'<details class="card flush group" data-fold="none" open>', overview)
    folded = re.search(
        rf'<details class="card flush group" data-fold="{tent.id}">\s*<summary>(.*?)</summary>', overview, re.S
    )
    assert words(folded[1]) == "Tent 2 devices 1 error"
    assert f'data-fold="{tent.id}" open>' in client.get("/inputs").text
    # The list asks for itself again by another name than its rows do. A row's "refresh" comes up to the
    # list too, and with the same name the whole list would be loaded with every row, used or not.
    assert re.search(r'<div id="arrangement"[^>]* hx-get="/devices" hx-trigger="relist" hx-swap="outerHTML"', overview)
    assert re.search(r'<tr [^>]*hx-get="/inputs/[^"]+/row\?on=devices" hx-trigger="refresh"', overview)
    assert "1 device" in client.get("/inputs").text and "1 devices" not in client.get("/inputs").text
    # A device can be added straight to a group, from the group
    assert f'href="/inputs/add?group={tent.id}">Add here</a>' in client.get("/inputs").text
    assert f'href="/outputs/add?group={room.id}">Add Output here</a>' in overview
    # Where a device is listed is nothing the daemon is told
    assert daemon.reloaded == []


def test_the_arrangement_is_changed_after_arrange_and_each_change_can_be_undone(client, daemon):
    gauge, load, third = add(client), add(client, "system_cpu_load"), add(client, "htu21d")
    relay = add_output(client)
    assert 'href="/inputs?arrange=1">Arrange</a>' in client.get("/inputs").text
    # Where arranging was before there was one arrangement
    assert client.get("/inputs/arrange").headers["location"] == "/inputs?arrange=1"
    for name in ("Tent", "Drying room"):
        change(client, "/devices/groups/new", back="inputs", name=name)
    tent, room = client.devices.groups()
    page = client.get("/inputs", params={"arrange": "1"}).text
    # Every group is there to drop something on, the ones with no Input too. Only Inputs are listed:
    # an Output is put among Outputs.
    assert page.count("No Inputs here.") == 3 and "GPIO pin: on and off" not in page and "Name of a new group" in page
    # What can be dragged, where its new place is sent, and what it can be dropped on
    row = f'<tr id="at-{third.id}" data-sort-item="device-input" data-id="{third.id}"'
    assert f'{row} data-move="/devices/{third.id}/move">' in page
    assert f'data-sort-item="group" data-id="{tent.id}" data-move="/devices/groups/{tent.id}/move"' in page
    assert f'<tbody data-sort-list="device-input" data-group="{tent.id}">' in page
    assert '<tbody data-sort-list="device-input" data-group="">' in page and page.count("data-sort-handle") == 5
    both = client.get("/devices", params={"arrange": "1"}).text
    assert f'<tbody data-sort-list="device-output" data-group="{room.id}">' in both and "No Outputs here." in both
    # The arrows say what the device comes after then, not a place counted from the top: the first can't
    # go up, the second goes to the top, the third after the first
    ups = re.findall(r'name="after" value="([^"]*)" data-focus="up-([^"]+)"[^>]*?( disabled)?>', page)
    assert ups[:3] == [("", gauge.id, " disabled"), ("", load.id, ""), (gauge.id, third.id, "")]
    downs = re.findall(r'name="after" value="([^"]*)" data-focus="down-([^"]+)"[^>]*?( disabled)?>', page)
    assert downs[:3] == [(load.id, gauge.id, ""), (third.id, load.id, ""), ("", third.id, " disabled")]
    assert f'<option value="{room.id}">Drying room</option>' in page and "data-submit-on-change" in page

    # An arrow, as its form sends it: down one is "after the next one"
    where, said = change(client, f"/devices/{gauge.id}/move", back="inputs", group="", after=load.id)
    assert shown(client, "inputs") == ["# Ungrouped", "CPU load", "Gauge", "HTU21D"]
    # The page says what was done, with what undoes it: the move to where it was
    after = client.get(where, params=said).text
    assert "Gauge was moved." in after
    undo = re.search(r'<form class="note bar undo" method="post" action="([^"]+)".*?</form>', after, re.S)
    assert undo[1] == f"/devices/{gauge.id}/move"
    fields = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', undo[0]))
    assert fields == {"csrf": client.csrf, "back": "inputs", "group": "", "after": ""}
    change(client, undo[1], **fields)
    assert shown(client, "inputs") == ["# Ungrouped", "Gauge", "CPU load", "HTU21D"]
    # The choice of a group puts it last there, and says where it is now
    for one in (third, gauge):
        where, said = change(client, f"/devices/{one.id}/move", back="inputs", group=tent.id)
    assert "Gauge is now in Tent, on every page." in client.get(where, params=said).text
    where, said = change(client, f"/devices/{gauge.id}/move", back="devices", group="")
    assert "Gauge is now in no group, on every page." in client.get(where, params=said).text
    change(client, f"/devices/{gauge.id}/move", group=tent.id, after=third.id)
    change(client, f"/devices/{relay.id}/move", group=tent.id)
    assert shown(client) == [
        "# Ungrouped",
        "CPU load",
        "# Tent",
        "HTU21D",
        "Gauge",
        "GPIO pin: on and off",
        "# Drying room",
    ]
    # Groups: moved, renamed and deleted, each with its undo
    where, said = change(client, f"/devices/groups/{room.id}/move", after="")
    assert said == {"arrange": "1", "group_moved": room.id, "from_after": tent.id}
    assert "The group Drying room was moved." in client.get(where, params=said).text
    where, said = change(client, f"/devices/groups/{tent.id}/rename", name="Tent 1")
    assert "The group Tent is called Tent 1 now." in client.get(where, params=said).text and said["from_name"] == "Tent"
    assert shown(client) == [
        "# Ungrouped",
        "CPU load",
        "# Drying room",
        "# Tent 1",
        "HTU21D",
        "Gauge",
        "GPIO pin: on and off",
    ]
    # A deleted group's undo carries what was in it, so the answer is the page itself
    deleted = client.post(f"/devices/groups/{tent.id}/delete", data={"csrf": client.csrf, "back": "devices"})
    assert (
        deleted.status_code == 200
        and "The group Tent 1 was deleted. What was in it is in no group now." in deleted.text
    )
    assert shown(client) == ["# Ungrouped", "CPU load", "HTU21D", "Gauge", "GPIO pin: on and off", "# Drying room"]
    undo = re.search(r'<form class="note bar undo" method="post" action="([^"]+)".*?</form>', deleted.text, re.S)
    sent = re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', undo[0])
    assert undo[1] == "/devices/groups/restore" and [value for name, value in sent if name == "device"] == [
        third.id,
        gauge.id,
        relay.id,
    ]
    form = {name: value for name, value in sent if name != "device"}
    form["device"] = [value for name, value in sent if name == "device"]
    assert client.post(undo[1], data=form).status_code == 303
    assert shown(client) == [
        "# Ungrouped",
        "CPU load",
        "# Drying room",
        "# Tent 1",
        "HTU21D",
        "Gauge",
        "GPIO pin: on and off",
    ]
    assert daemon.reloaded == []

    # What can't be done is said on the page it was tried on
    wrong = client.post("/devices/groups/new", data={"csrf": client.csrf, "back": "inputs", "name": " "})
    assert wrong.status_code == 400 and "A group needs a name" in wrong.text and "Name of a new group" in wrong.text
    for path, sent in (
        (f"/devices/{gauge.id}/move", {"group": "no-such-group"}),
        ("/devices/no-such-device/move", {"group": ""}),
        ("/devices/groups/no-such-group/delete", {}),
        ("/devices/groups/no-such-group/move", {"after": ""}),
    ):
        answer = client.post(path, data={"csrf": client.csrf} | sent)
        assert answer.status_code == 404 and 'data-arrangement="devices"' in answer.text, path
    # A page it wasn't sent from is the overview, and a form from somewhere else is refused
    assert change(client, f"/devices/{gauge.id}/move", back="//elsewhere.example", group="")[0] == "/devices"
    assert client.post(f"/devices/{gauge.id}/move", data={"group": ""}).status_code == 403
    # Arranging is changing settings
    before = shown(client)
    as_role(client, "monitor")
    listed = client.get("/inputs", params={"arrange": "1"}).text
    assert "Arrange" not in listed and "data-sort-handle" not in listed and 'href="/inputs/add' not in listed
    for path in (
        f"/devices/{gauge.id}/move",
        "/devices/groups/new",
        "/devices/groups/restore",
        f"/devices/groups/{room.id}/rename",
        f"/devices/groups/{room.id}/move",
        f"/devices/groups/{room.id}/delete",
    ):
        assert client.post(path, data={"csrf": client.csrf, "name": "x", "group": ""}).status_code == 403, path
    assert shown(client) == before


def test_the_note_with_undo_is_only_for_the_change_this_login_just_made(client, monkeypatch):
    add(client)
    where, said = change(client, "/devices/groups/new", name="Tent")
    (tent,) = client.devices.groups()

    def note(sent):
        page = client.get(where, params=sent).text
        return "The group Tent was added." in page, 'class="note bar undo"' in page

    assert note(said) == (True, True)
    # An address that wasn't given out for a change: made up, changed, or without what signs it
    plain = {"arrange": "1", "added": tent.id}
    assert note(plain) == (False, False)
    assert note(plain | {"at": said["at"], "sig": "0" * 32}) == (False, False)
    assert note(dict(said) | {"at": str(int(said["at"]) + 1)}) == (False, False)
    assert note(dict(said) | {"at": "soon"}) == (False, False)
    # A signature with a letter that a signature never has is a wrong one like any other, and no error
    assert client.get(where, params=dict(said) | {"sig": "\u00e9" * 32}).status_code == 200
    assert note(dict(said) | {"sig": "\u00e9" * 32}) == (False, False)
    other, _ = change(client, "/devices/groups/new", name="Shed")
    shed = client.devices.groups()[1]
    assert 'class="note bar undo"' not in client.get(other, params=dict(said) | {"added": shed.id}).text
    # What one change was signed for doesn't make another kind of change of it
    renamed = {name: value for name, value in said.items() if name != "added"} | {"renamed": tent.id, "from_name": "X"}
    assert 'class="note bar undo"' not in client.get(where, params=renamed).text
    # The same address in someone else's browser: a link that was sent says nothing and undoes nothing
    as_role(client, "editor")
    assert note(said) == (False, False) and "Tent" in client.get(where, params=said).text
    # And it's for going back to the page a moment later, not for much later
    where, said = change(client, "/devices/groups/new", name="Tent")
    assert note(said) == (True, True)
    monkeypatch.setattr("mycodo.web.devices.NOTE_LASTS", -1)
    assert note(said) == (False, False)


def test_a_rename_is_undone_only_while_the_name_is_the_one_that_was_set(client):
    change(client, "/devices/groups/new", name="Tent")
    (tent,) = client.devices.groups()
    where, said = change(client, f"/devices/groups/{tent.id}/rename", name="Grow tent")
    page = client.get(where, params=said).text
    assert "The group Tent is called Grow tent now." in page
    undo = re.search(r'<form class="note bar undo" method="post" action="([^"]+)".*?</form>', page, re.S)
    fields = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', undo[0]))
    assert fields == {"csrf": client.csrf, "back": "devices", "name": "Tent", "if_name": "Grow tent"}
    # Someone else gives it another name before Undo is pressed: theirs stays, and the page says so
    client.devices.rename_group(tent.id, "Veg tent")
    answer = client.post(undo[1], data=fields)
    assert answer.status_code == 400
    assert "The group was renamed meanwhile: it&#39;s called Veg tent now" in answer.text
    assert client.devices.group(tent.id).name == "Veg tent"
    # The page loaded again doesn't offer it either: the rename it would undo isn't the last one, and
    # an Undo made from the name the group has now would take theirs away after all
    again = client.get(where, params=said).text
    assert 'class="note bar undo"' not in again and "is called" not in again and "Veg tent" in again
    assert said == {"arrange": "1", "renamed": tent.id, "from_name": "Tent", "to_name": "Grow tent"}
    # With nothing in between, Undo gives the name back
    where, said = change(client, f"/devices/groups/{tent.id}/rename", name="Grow tent")
    undo = re.search(r'<form class="note bar undo".*?</form>', client.get(where, params=said).text, re.S)
    fields = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', undo[0]))
    change(client, f"/devices/groups/{tent.id}/rename", **{name: fields[name] for name in ("name", "if_name")})
    assert client.devices.group(tent.id).name == "Veg tent"
    # A page's own rename field sends no such condition
    change(client, f"/devices/groups/{tent.id}/rename", name="Tent")
    assert client.devices.group(tent.id).name == "Tent"


def test_a_device_is_added_straight_to_a_group(client):
    change(client, "/devices/groups/new", name="Tent")
    (tent,) = client.devices.groups()
    # In no group at first. From a group, that group is chosen already.
    page = client.get("/inputs/add").text
    assert '<option value="" selected>Ungrouped</option>' in page and f'<option value="{tent.id}">Tent</option>' in page
    assert '<option value="new">A new group…</option>' in page
    assert (
        f'<option value="{tent.id}" selected>Tent</option>' in client.get("/inputs/add", params={"group": tent.id}).text
    )
    assert '<option value="" selected>' in client.get("/inputs/add", params={"group": "no-such-group"}).text
    # One form for all the modules: each module's button says which module it adds
    assert (
        page.count('<form method="post" action="/inputs/add"') == 1
        and '<button type="submit" class="primary" name="module" value="gauge"' in page
    )

    def added(**sent):
        answer = client.post("/inputs/add", data={"csrf": client.csrf, "module": "gauge"} | sent)
        assert answer.status_code == 303, answer.text[:300]
        return client.devices.get(answer.headers["location"].split("/")[2].split("?")[0])

    assert added().group_id is None and added(group="").group_id is None
    assert added(group=tent.id).group_id == tent.id
    # A new group is made with the first device that goes in it
    new = added(group="new", new_group=" Shed ")
    assert [group.name for group in client.devices.groups()] == ["Tent", "Shed"]
    assert new.group_id == client.devices.groups()[1].id

    # Nothing is added, and no group made, for what can't be
    def refused(**sent):
        answer = client.post("/inputs/add", data={"csrf": client.csrf, "module": "gauge"} | sent)
        return answer.status_code, answer.text

    # A new group without a name: the page again, with the choice as it was
    status, again = refused(group="new", new_group=" ")
    assert status == 400 and "Not added. A group needs a name" in again
    assert '<option value="new" selected>' in again
    # A group that was deleted since the page was loaded isn't taken as no group: it's chosen again
    status, again = refused(group="no-such-group")
    assert status == 404 and "The group that was chosen isn&#39;t there any more." in again
    assert '<option value="" selected>Ungrouped</option>' in again and 'value="gauge"' in again
    assert refused(group="new", new_group="Cellar", module="no_such")[0] == 400
    assert len(client.devices.all("input")) == 4 and len(client.devices.groups()) == 2
    # A device's arrows send the group it's in. A form that sends none leaves it in its group.
    change(client, f"/devices/{new.id}/move", after="")
    assert client.devices.get(new.id).group_id == new.group_id
    # Enter in the new group's name sends the form with its first button, which can't be pressed: not
    # with the first module's Add
    first = re.search(r'<form method="post" action="/inputs/add".*?<button[^>]*>', page, re.S)[0]
    assert first.endswith('<button type="submit" disabled hidden>')
    # An Output goes into the same groups
    assert add_output(client, tent.id).group_id == tent.id


def test_a_search_shows_what_matches_and_opens_its_groups(client):
    gauge, load = add(client), add(client, "system_cpu_load")
    relay = add_output(client)
    for name in ("Tent", "Drying room"):
        change(client, "/devices/groups/new", name=name)
    tent, room = client.devices.groups()
    change(client, f"/devices/{load.id}/move", group=tent.id)
    change(client, f"/devices/{relay.id}/move", group=room.id)
    change(client, f"/devices/{gauge.id}/move", group=room.id)
    assert 'type="search" name="q"' in client.get("/devices").text
    # By a device's name or its module's, every word: the groups that have one, open
    assert shown(client, q="gauge") == ["# Drying room", "Gauge"]
    found = client.get("/devices", params={"q": "GPIO off"}).text
    assert f'data-fold="{room.id}" open>' in found and "CPU load" not in found and ">Gauge<" not in found
    # By a group's name: all of that group
    assert shown(client, q="drying") == ["# Drying room", "Gauge", "GPIO pin: on and off"]
    assert shown(client, "outputs", q="drying") == ["# Drying room", "GPIO pin: on and off"]
    nothing = client.get("/devices", params={"q": "barometer"}).text
    assert "Nothing matches that." in nothing and "Nothing here yet." not in nothing
    # As htmx asks while the user types: the arrangement alone, which asks for itself with the search
    part = client.get("/devices", params={"q": "cpu"}, headers={"HX-Request": "true"}).text
    assert "<html" not in part and part.lstrip().startswith('<div id="arrangement"')
    assert (
        'id="arrangement" data-arrangement="devices" data-live hx-get="/devices?q=cpu"' in part
        and "data-searched" in part
    )
    assert "CPU load" in part and "Gauge" not in part
    # No search while arranging: everything is there to be moved
    assert "Gauge" in client.get("/devices", params={"q": "cpu", "arrange": "1"}).text


def test_other_open_pages_are_told_when_the_arrangement_changes(client, daemon, database):
    gauge = add(client)
    key, _ = client.users.add_api_key(client.users.all()[0].id, "tests")
    api = Api(client, key)
    sent = {"csrf": client.csrf, "back": "inputs", "name": "Tent"}

    def stream(*requests):
        """What a page's stream of events says while these are asked for."""

        async def events():
            for method, path, more in requests:
                answer = await client._client.request(method, path, **more)
                assert answer.status_code < 400, answer.text[:300]
            return
            yield

        daemon.events = events
        return client.get("/live/events").text.split("\n\n")[1:-2]

    # From a page: which page it was, so that it doesn't count its own change as someone else's
    told = stream(
        ("POST", "/devices/groups/new", {"data": sent}),
        ("POST", f"/devices/{gauge.id}/move", {"data": sent | {"group": "", "from": "page-1"}}),
    )
    assert told == ['event: arranged\ndata: {"from": ""}', 'event: arranged\ndata: {"from": "page-1"}']
    (tent,) = client.devices.groups()
    # Through the API, and when a device is added or deleted: what a list shows has changed
    headers = {"Authorization": f"Bearer {key}"}
    told = stream(
        ("POST", f"/api/v1/devices/{gauge.id}/move", {"json": {"group_id": tent.id}, "headers": headers}),
        ("PATCH", f"/api/v1/groups/{tent.id}", {"json": {"name": "Tent 1"}, "headers": headers}),
        ("POST", "/api/v1/groups", {"json": {"name": "Room"}, "headers": headers}),
        ("POST", "/api/v1/devices", {"json": {"module": "gauge"}, "headers": headers}),
        ("DELETE", f"/api/v1/groups/{tent.id}", {"headers": headers}),
        ("DELETE", f"/api/v1/devices/{gauge.id}", {"headers": headers}),
        ("POST", "/inputs/add", {"data": sent | {"module": "gauge"}}),
    )
    assert told == ['event: arranged\ndata: {"from": ""}'] * 7

    # What can't be done changed nothing, and nobody is told
    async def refused():
        answer = await client._client.post("/devices/groups/new", data=sent | {"name": " "})
        assert answer.status_code == 400
        return
        yield

    daemon.events = refused
    assert client.get("/live/events").text.split("\n\n")[1:-2] == []
    assert api.get("/groups").status_code == 200


def test_a_device_deleted_deactivated_or_failing_shows_on_the_other_pages(client, daemon):
    load, gone = add(client, "system_cpu_load"), add(client, "htu21d")
    change(client, "/devices/groups/new", name="Tent")
    (tent,) = client.devices.groups()
    change(client, f"/devices/{load.id}/move", group=tent.id)
    change(client, f"/devices/{gone.id}/move", group=tent.id)
    client.devices.update(load.id, enabled=True)
    daemon.states[load.id] = {"state": "running", "message": "", "errors": 0}
    part = {"HX-Request": "true"}
    # A row on the overview asks for itself as one of the overview, and its button leads back there
    row = client.get(f"/inputs/{load.id}/row", params={"on": "devices"}, headers=part).text
    assert f'hx-get="/inputs/{load.id}/row?on=devices"' in row and 'name="back" value="/devices"' in row
    assert f'hx-get="/inputs/{load.id}/row"' in client.get(f"/inputs/{load.id}/row", headers=part).text
    # Failing: the row says so, and so does the line of its group, which is what a folded group shows
    daemon.states[load.id] = {"state": "error", "message": "No answer", "errors": 3}
    assert ">Error<" in client.get(f"/inputs/{load.id}/row", params={"on": "devices"}, headers=part).text
    again = client.get("/devices", headers=part).text
    assert "<html" not in again and re.search(r"2 devices</span>\s*<span class=\"tag error\">1 error</span>", again)
    # Deactivated from the overview: back to the overview, where it's inactive
    off = client.post(f"/inputs/{load.id}/active", data={"csrf": client.csrf, "active": "off", "back": "/devices"})
    assert (off.status_code, off.headers["location"]) == (303, "/devices")
    again = client.get("/devices", headers=part).text
    assert ">Inactive<" in again and "1 error" not in again
    # Deleted: its row, asked for by a page that still shows it, says it's gone, and the arrangement
    # that's asked for again is without it
    deleted = client.post(f"/inputs/{gone.id}/delete", data={"csrf": client.csrf})
    assert deleted.status_code == 303
    assert client.get(f"/inputs/{gone.id}/row", params={"on": "devices"}, headers=part).status_code == 200
    again = client.get("/devices", headers=part).text
    assert "HTU21D" not in again and "1 device</span>" in again
    # A page that's arranged while it happens: moving after the one that's gone puts it last, and
    # moving the one that's gone says so on the page
    assert change(client, f"/devices/{load.id}/move", group="", after=gone.id)[0] == "/devices"
    late = client.post(f"/devices/{gone.id}/move", data={"csrf": client.csrf, "back": "inputs", "group": ""})
    assert late.status_code == 404 and 'data-arrangement="inputs"' in late.text and "data-arranging" in late.text


def test_what_uses_a_device_is_on_its_page(client, daemon):
    gauge = add(client)
    relay = add_output(client)
    channel = relay.channels[0]
    nothing = client.get(f"/outputs/{relay.id}").text
    # Above the log, folded, with how many there are
    assert re.search(
        r'<details class="card used-by" id="used-by">\s*<summary><h2>Used by <span class="muted">\(0\)</span>', nothing
    )
    assert (
        nothing.index('id="used-by"') < nothing.index('<div id="log"')
        and "Nothing has it chosen in an option." in nothing
    )
    assert "and programs that use the API" in nothing
    uses = {"measurement": {"measurement": gauge.measurements[0].id}, "raise_output": {"channel": channel.id}}
    day = client.devices.add("function", "test_regulator", name="Day", options=uses)
    page = client.get(f"/outputs/{relay.id}").text
    assert 'Used by <span class="muted">(1)</span>' in page
    line = re.search(r'<details class="card used-by".*?<tbody>(.*?)</tbody>', page, re.S)[1]
    assert words(line) == "Day Function Output to raise Deactivated"
    # One Function alone has no order to be put in
    assert "Which Function decides" not in page
    on_input = client.get(f"/inputs/{gauge.id}").text
    assert 'Used by <span class="muted">(1)</span>' in on_input and "Temperature" in on_input
    # Two that use the same channel can be put in an order: the ones with a number decide alone
    night = client.devices.add("function", "test_regulator", name="Night", options=uses)
    page = client.get(f"/outputs/{relay.id}").text
    assert "Which Function decides" in page and page.count('name="function"') == 2
    assert f'action="/outputs/{relay.id}/channels/{channel.id}/order"' in page

    def order(**ranks):
        sent = {"csrf": client.csrf, "function": [day.id, night.id]} | {
            f"rank.{one}": rank for one, rank in ranks.items()
        }
        answer = client.post(f"/outputs/{relay.id}/channels/{channel.id}/order", data=sent)
        assert (answer.status_code, answer.headers["location"]) == (303, f"/outputs/{relay.id}?saved=order#used-by")
        return client.devices.get(relay.id).channels[0].settings["order"]

    assert order(**{night.id: "1"}) == [night.id]
    # The daemon is told, which doesn't start the Output again for it
    assert daemon.reloaded == [relay.id]
    assert order(**{day.id: "2", night.id: "1"}) == [night.id, day.id]
    # Two with the same number stay as they were shown, and no number is out of the order
    assert order(**{day.id: "1", night.id: "1"}) == [day.id, night.id]
    assert order(**{day.id: "", night.id: "first"}) == []
    # A digit that isn't a number to count with, and more digits than there are places, are no number
    assert order(**{day.id: "\u00b2", night.id: "9" * 5000}) == []
    assert order(**{day.id: "\u0663", night.id: "0"}) == []
    # A Function that only reads the Output's measurement asks nothing of it: it's listed, and isn't
    # one of those that decide
    watcher = {"also_watch": [{"measurement": relay.measurements[0].id}]}
    client.devices.add("function", "test_regulator", name="Watcher", options=watcher)
    page = client.get(f"/outputs/{relay.id}").text
    assert 'Used by <span class="muted">(3)</span>' in page and "Watcher" in page
    assert page.count('name="function"') == 2
    order(**{night.id: "2"})
    page = client.get(f"/outputs/{relay.id}", params={"saved": "order"}).text
    assert '<details class="card used-by" id="used-by" open>' in page
    # The one in the order first, with its place chosen
    places = re.findall(rf'<select name="rank\.({ID})".*?</select>', page, re.S)
    assert places == [night.id, day.id]
    assert re.search(rf'name="rank\.{night.id}".*?<option value="1" selected>1</option>', page, re.S)
    # Someone who can't change settings sees it and can't change it
    as_role(client, "monitor")
    assert "Save the order" not in client.get(f"/outputs/{relay.id}").text
    sent = {"csrf": client.csrf, "function": [day.id], f"rank.{day.id}": "1"}
    assert client.post(f"/outputs/{relay.id}/channels/{channel.id}/order", data=sent).status_code == 403
    assert client.devices.get(relay.id).channels[0].settings["order"] == [night.id]
