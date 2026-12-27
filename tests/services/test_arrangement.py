"""The one arrangement every list shows: groups that hold devices of every kind, and each kind's order in a group."""

import random
import threading
from functools import partial

import pytest

from mycodo.registry import InvalidOptions
from mycodo.services import DeviceService, NotAllowed, NotFound, ServiceError
from mycodo.services.devices import UNSET, GroupDeleted, Place

KINDS = ("input", "output", "function")
MODULES = {"input": "test_sensor", "output": "test_relays", "function": "test_regulator"}


@pytest.fixture
def devices(database, registry, tmp_path):
    # Not the buses of the machine the tests run on
    return DeviceService(database, registry, sys=tmp_path / "sys")


def add(devices, kind, name, group_id=None):
    return devices.add(kind, MODULES[kind], name=name, group_id=group_id)


def everything(devices):
    """The overview by names: for each part its group (None: in no group), its Inputs, Outputs and Functions."""
    return [
        (part.group.name if part.group else None, *([device.name for device in part.devices[kind]] for kind in KINDS))
        for part in devices.arrangement()
    ]


def order(devices, kind="input"):
    """A kind's list as it's shown: the names in no group, then each group's name with its devices' names."""
    return [
        [*([part.group.name] if part.group else []), *(device.name for device in part.devices[kind])]
        for part in devices.arrangement([kind])
    ]


def places(devices, kinds=KINDS):
    """Where everything is, by IDs: comparable between what one list shows and another."""
    return [
        (part.group.id if part.group else None, {kind: [device.id for device in part.devices[kind]] for kind in kinds})
        for part in devices.arrangement(kinds)
    ]


def test_a_group_holds_every_kind_and_a_kinds_list_is_the_overview_without_the_rest(devices):
    tent = devices.add_group(" Tent ")
    room = devices.add_group("Drying room")
    assert (tent.name, tent.position, room.position) == ("Tent", 0, 1)
    add(devices, "input", "A")
    add(devices, "output", "X", tent.id)
    add(devices, "input", "B", tent.id)
    regulator = add(devices, "function", "F", tent.id)
    add(devices, "output", "Y", room.id)
    # What's in no group first, then each group in its place
    assert everything(devices) == [
        (None, ["A"], [], []),
        ("Tent", ["B"], ["X"], ["F"]),
        ("Drying room", [], ["Y"], []),
    ]
    # A kind's list has every group, the ones with none of its kind too: a device can be put there
    assert order(devices, "input") == [["A"], ["Tent", "B"], ["Drying room"]]
    assert order(devices, "output") == [[], ["Tent", "X"], ["Drying room", "Y"]]
    whole = places(devices)
    for kinds in (["input"], ["output"], ["function"], ["function", "input"], ["output", "nothing"]):
        shown = [kind for kind in KINDS if kind in kinds]
        assert places(devices, shown) == [(group, {kind: found[kind] for kind in shown}) for group, found in whole]
    # A new device is the last of its kind in its group
    add(devices, "input", "C", tent.id)
    add(devices, "input", "D")
    assert order(devices, "input") == [["A", "D"], ["Tent", "B", "C"], ["Drying room"]]
    assert devices.get(regulator.id).group_id == tent.id
    with pytest.raises(NotFound, match="There's no such group"):
        devices.add("input", "test_sensor", group_id="no-such-group")
    with pytest.raises(NotAllowed, match="An Action is listed under the device it belongs to"):
        devices.add("action", "test_switch", parent_id=regulator.id, group_id=tent.id)
    assert len(devices.all("input")) == 4


def test_a_device_is_put_after_another_of_its_kind_and_the_answer_undoes_it(devices):
    a, b, c, d = (add(devices, "input", name) for name in "ABCD")
    x = add(devices, "output", "X")
    tent = devices.add_group("Tent")
    # First, and after another one
    moved = devices.move(d.id, None, None)
    assert order(devices) == [["D", "A", "B", "C"], ["Tent"]]
    assert (moved.before, moved.now) == (Place(None, c.id), Place(None, None))
    moved = devices.move(d.id, None, b.id)
    assert order(devices) == [["A", "B", "D", "C"], ["Tent"]]
    assert (moved.before, moved.now, moved.device.id) == (Place(None, None), Place(None, b.id), d.id)
    # Not said after which: last. So is after one of another kind, and after one that isn't there.
    devices.move(a.id, None)
    assert order(devices) == [["B", "D", "C", "A"], ["Tent"]]
    devices.move(b.id, None, x.id)
    devices.move(d.id, None, "no-such-device")
    assert order(devices) == [["C", "A", "B", "D"], ["Tent"]]
    # After itself is where it is
    assert devices.move(a.id, None, a.id).now == Place(None, c.id)
    assert order(devices) == [["C", "A", "B", "D"], ["Tent"]]
    # Into a group: last, first, or after one that's there
    devices.move(b.id, tent.id)
    devices.move(c.id, tent.id, None)
    moved = devices.move(a.id, tent.id, c.id)
    assert order(devices) == [["D"], ["Tent", "C", "A", "B"]]
    assert (moved.before, moved.now) == (Place(None, None), Place(tent.id, c.id))
    # Undo is the move to where it was
    devices.move(a.id, moved.before.group_id, moved.before.after)
    assert order(devices) == [["A", "D"], ["Tent", "C", "B"]]
    # After one that was put in another group since: the last of the group that was asked for
    assert devices.move(d.id, tent.id, a.id).now == Place(tent.id, b.id)
    assert order(devices) == [["A"], ["Tent", "C", "B", "D"]]
    # An Output's place is among the Outputs, wherever the Inputs are
    assert devices.move(x.id, tent.id, c.id).now == Place(tent.id, None)
    assert everything(devices) == [(None, ["A"], [], []), ("Tent", ["C", "B", "D"], ["X"], [])]
    # Where a device is listed is nothing the daemon takes it up again for: it notices a device by when
    # it was changed
    for one in (a, b, c, d, x):
        assert devices.get(one.id).updated_at == one.updated_at
    with pytest.raises(NotFound, match="There's no such group"):
        devices.move(a.id, "no-such-group")
    with pytest.raises(NotFound):
        devices.move("no-such-device", None)
    regulator = add(devices, "function", "F")
    switch = devices.add("action", "test_switch", parent_id=regulator.id)
    with pytest.raises(NotAllowed, match="An Action is ordered under the device it belongs to"):
        devices.move(switch.id, None)
    assert order(devices) == [["A"], ["Tent", "C", "B", "D"]]


def test_a_move_that_names_no_group_stays_in_the_group(devices):
    a, b, c = (add(devices, "input", name) for name in "ABC")
    tent = devices.add_group("Tent")
    for one in (a, b, c):
        devices.move(one.id, tent.id)
    moved = devices.move(c.id, after=None)
    assert (moved.before, moved.now) == (Place(tent.id, b.id), Place(tent.id, None))
    assert devices.move(c.id).now == Place(tent.id, b.id)
    assert devices.move(c.id, UNSET, a.id).now == Place(tent.id, a.id)
    assert order(devices) == [[], ["Tent", "A", "C", "B"]]
    # In no group, it stays in none
    loose = add(devices, "input", "D")
    assert devices.move(loose.id, after=None).now == Place(None, None)


def test_a_new_group_is_made_with_its_first_device_or_not_at_all(devices):
    first = devices.add("input", "test_sensor", name="A", new_group=" Shed ")
    (shed,) = devices.groups()
    assert (shed.name, first.group_id) == ("Shed", shed.id)
    devices.add("output", "test_relays", name="X", new_group="Attic")
    assert [(group.name, group.position) for group in devices.groups()] == [("Shed", 0), ("Attic", 1)]
    # What can't be added leaves no group behind
    regulator = devices.add("function", "test_regulator", name="Regulator")
    for refused, sent in (
        (ServiceError, {"kind": "input", "module_id": "test_sensor", "new_group": " "}),
        (NotAllowed, {"kind": "input", "module_id": "test_sensor", "new_group": "Cellar", "group_id": shed.id}),
        (NotAllowed, {"kind": "action", "module_id": "test_switch", "new_group": "Cellar", "parent_id": regulator.id}),
        (NotAllowed, {"kind": "action", "module_id": "test_switch", "new_group": "Cellar"}),
        (NotFound, {"kind": "input", "module_id": "no_such_module", "new_group": "Cellar"}),
        (InvalidOptions, {"kind": "input", "module_id": "test_sensor", "new_group": "Cellar", "options": {"no": 1}}),
    ):
        with pytest.raises(refused):
            devices.add(**sent)
    assert [group.name for group in devices.groups()] == ["Shed", "Attic"]
    assert len(devices.all("input")) == 1


def test_groups_are_added_named_moved_and_deleted_and_each_answer_undoes_it(devices):
    a, b = (add(devices, "input", name) for name in "AB")
    x = add(devices, "output", "X")
    names = lambda: [group.name for group in devices.groups()]  # noqa: E731
    tent = devices.add_group("Tent")
    room = devices.add_group("Room")
    shed = devices.add_group("Shed", after=None)
    cellar = devices.add_group("Cellar", after=tent.id)
    devices.add_group("Attic", after="no-such-group")
    assert names() == ["Shed", "Tent", "Cellar", "Room", "Attic"]
    assert [group.position for group in devices.groups()] == [0, 1, 2, 3, 4]
    assert devices.group(cellar.id).name == "Cellar"
    renamed = devices.rename_group(tent.id, " Tent 1 ")
    assert (renamed.group.name, renamed.name) == ("Tent 1", "Tent")
    # A rename is undone only while the name is the one that was set: someone else's since then stays
    devices.rename_group(tent.id, "Veg tent")
    with pytest.raises(NotAllowed, match="renamed meanwhile: it's called Veg tent now"):
        devices.rename_group(tent.id, renamed.name, only_from="Tent 1")
    assert devices.group(tent.id).name == "Veg tent"
    assert devices.rename_group(tent.id, "Tent 1", only_from="Veg tent").name == "Veg tent"
    # Two can be called the same: they're two all the same
    assert devices.rename_group(room.id, "Tent 1").name == "Room"
    devices.rename_group(room.id, "Room")
    moved = devices.move_group(room.id, None)
    assert (moved.after, moved.group.position) == (cellar.id, 0)
    assert names() == ["Room", "Shed", "Tent 1", "Cellar", "Attic"]
    devices.move_group(room.id, moved.after)
    assert names() == ["Shed", "Tent 1", "Cellar", "Room", "Attic"]
    assert devices.move_group(shed.id).after is None
    assert devices.move_group(cellar.id, "no-such-group").after == tent.id
    assert names() == ["Tent 1", "Room", "Attic", "Shed", "Cellar"]
    for bad, message in (("  ", "A group needs a name"), ("x" * 101, "A group's name has at most 100 characters")):
        with pytest.raises(ServiceError, match=message):
            devices.add_group(bad)
        with pytest.raises(ServiceError, match=message):
            devices.rename_group(tent.id, bad)
    for change in (devices.group, devices.delete_group, devices.move_group, lambda one: devices.rename_group(one, "x")):
        with pytest.raises(NotFound, match="There's no such group"):
            change("no-such-group")
    # A group that's deleted leaves its devices, in no group, after the ones that were there
    c = add(devices, "input", "C")
    for one in (b, a, x):
        devices.move(one.id, tent.id)
    devices.move_group(tent.id, room.id)
    before = places(devices)
    gone = devices.delete_group(tent.id)
    assert gone == GroupDeleted("Tent 1", room.id, (b.id, a.id, x.id))
    assert everything(devices)[0] == (None, ["C", "B", "A"], ["X"], [])
    assert names() == ["Room", "Attic", "Shed", "Cellar"]
    assert [group.position for group in devices.groups()] == [0, 1, 2, 3]
    # Made again with what it had, where it was. Only its ID is another.
    again = devices.add_group(gone.name, gone.after, gone.devices)
    assert [(tent.id if group == again.id else group, found) for group, found in places(devices)] == before
    # What was put elsewhere since stays there, and a device that's gone is passed over
    gone = devices.delete_group(again.id)
    devices.move(b.id, room.id)
    devices.delete(x.id)
    again = devices.add_group(gone.name, gone.after, [*gone.devices, "no-such-device"])
    assert everything(devices) == [
        (None, ["C"], [], []),
        ("Room", ["B"], [], []),
        ("Tent 1", ["A"], [], []),
        ("Attic", [], [], []),
        ("Shed", [], [], []),
        ("Cellar", [], [], []),
    ]
    # A device that's deleted leaves its group as it was
    devices.delete(a.id)
    assert devices.group(again.id).name == "Tent 1"
    for one in (b, c):
        assert devices.get(one.id).updated_at == one.updated_at


class Model:
    """The arrangement as it should be, kept without a database: what every change is compared with."""

    def __init__(self):
        self.groups = []
        self.listed = {(None, kind): [] for kind in KINDS}
        self.kind = {}

    def where(self, device):
        return next(group for (group, kind), found in self.listed.items() if device in found)

    @staticmethod
    def put(found, one, after):
        if after == one and one in found:
            return list(found)
        others = [other for other in found if other != one]
        at = 0 if after is None else others.index(after) + 1 if after in others else len(others)
        return [*others[:at], one, *others[at:]]

    def add(self, device, kind, group):
        self.kind[device] = kind
        self.listed[group, kind].append(device)

    def delete(self, device):
        self.listed[self.where(device), self.kind.pop(device)].remove(device)

    def move(self, device, group, after):
        kind, was = self.kind[device], self.where(device)
        if was != group:
            self.listed[was, kind].remove(device)
        self.listed[group, kind] = self.put(self.listed[group, kind], device, after)

    def add_group(self, group, after, devices=()):
        self.groups = self.put(self.groups, group, after)
        for kind in KINDS:
            loose = self.listed[None, kind]
            its = [device for device in devices if device in loose]
            self.listed[None, kind] = [device for device in loose if device not in its]
            self.listed[group, kind] = its

    def move_group(self, group, after):
        self.groups = self.put(self.groups, group, after)

    def delete_group(self, group):
        self.groups.remove(group)
        for kind in KINDS:
            self.listed[None, kind] += self.listed.pop((group, kind))

    def places(self, kinds=KINDS):
        return [(group, {kind: list(self.listed[group, kind]) for kind in kinds}) for group in [None, *self.groups]]


def test_a_thousand_changes_leave_every_list_showing_the_same(devices):
    """Random adds, moves, deletions and undos, by a fixed seed: after each, the arrangement is what it
    should be, every device is in exactly one place, and now and then every kind's list is compared too."""
    chance = random.Random(4)
    model = Model()
    undo, todo_before, deleted = None, "", None

    def somewhere(extra=()):
        return chance.choice([None, *model.groups, *extra])

    def after_what(candidates):
        return chance.choice([None, UNSET, "no-such-one", *candidates])

    for number in range(1000):
        todo = chance.choice(
            ["add"] * 3 + ["move"] * 8 + ["delete", "add_group", "rename", "move_group", "delete_group"] + ["undo"] * 4
        )
        before = model.places()
        if todo == "add" and len(model.kind) < 40:
            kind, group = chance.choice(KINDS), somewhere()
            model.add(add(devices, kind, f"D{number}", group).id, kind, group)
            undo = None
        elif todo == "delete" and model.kind:
            device = chance.choice(sorted(model.kind))
            devices.delete(device)
            model.delete(device)
            undo = None
        elif todo == "move" and model.kind:
            device, group = chance.choice(sorted(model.kind)), somewhere()
            after = after_what(sorted(model.kind))
            moved = devices.move(device, group, after)
            model.move(device, group, after)
            undo = (partial(devices.move, device, moved.before.group_id, moved.before.after), before)
        elif todo == "add_group" and len(model.groups) < 8:
            after = after_what(model.groups)
            group = devices.add_group(f"G{number}", after)
            model.add_group(group.id, after)
            undo = None
        elif todo == "rename" and model.groups:
            devices.rename_group(chance.choice(model.groups), f"N{number}")
            undo = None
        elif todo == "move_group" and model.groups:
            group, after = chance.choice(model.groups), after_what(model.groups)
            changed = devices.move_group(group, after)
            model.move_group(group, after)
            undo = (partial(devices.move_group, group, changed.after), before)
        elif todo == "delete_group" and model.groups:
            group = chance.choice(model.groups)
            gone = devices.delete_group(group)
            model.delete_group(group)
            undo = (partial(devices.add_group, gone.name, gone.after, gone.devices), before)
        elif todo == "undo" and undo is not None:
            # The change before this one is taken back: everything is where it was before it
            (take_back, was), undo = undo, None
            made = take_back()
            if todo_before == "delete_group":
                # The group that's made again has another ID
                was = [(made.id if group == deleted else group, found) for group, found in was]
            model.groups = [group for group, _ in was if group is not None]
            model.listed = {(group, kind): list(found[kind]) for group, found in was for kind in KINDS}
        else:
            continue
        todo_before, deleted = todo, group if todo == "delete_group" else None
        now = places(devices)
        assert now == model.places(), (number, todo)
        found = [device for _, kinds in now for listed in kinds.values() for device in listed]
        assert sorted(found) == sorted(model.kind), (number, todo)
        if number % 25 == 0:
            for kind in KINDS:
                assert places(devices, [kind]) == [(group, {kind: all_kinds[kind]}) for group, all_kinds in now]
            assert [group.position for group in devices.groups()] == list(range(len(model.groups)))
    assert len(model.kind) > 10 and model.groups


def test_two_who_arrange_at_once_dont_undo_each_other(devices):
    a, b, c, d = (add(devices, "input", name) for name in "ABCD")
    tent = devices.add_group("Tent")
    # Both look at A B C D. One puts D after A. The other, whose page still shows the old order, moves B
    # down one, which their page says is "after C".
    devices.move(d.id, None, a.id)
    devices.move(b.id, None, c.id)
    # Both got what they asked for. Counted as places from the top, B to the third place would have
    # put it between D and C.
    assert order(devices) == [["A", "D", "C", "B"], ["Tent"]]
    # One deletes the group the other drops something into, or the device the other moves: the second
    # is told, and nothing is half done
    devices.delete_group(tent.id)
    with pytest.raises(NotFound, match="There's no such group"):
        devices.move(a.id, tent.id, None)
    devices.delete(d.id)
    with pytest.raises(NotFound):
        devices.move(d.id, None, None)
    # After a device that's gone meanwhile: last
    devices.move(a.id, None, d.id)
    assert order(devices) == [["C", "B", "A"]]


def test_moves_from_many_at_the_same_moment_leave_everything_in_one_place(devices):
    made = [add(devices, kind, f"{kind} {number}") for kind in ("input", "output") for number in range(6)]
    groups = [devices.add_group(name).id for name in ("Tent", "Room")]
    failed = []

    def arrange(seed):
        chance = random.Random(seed)
        try:
            for _ in range(40):
                one = chance.choice(made)
                devices.move(
                    one.id, chance.choice([None, *groups]), chance.choice([None, UNSET, chance.choice(made).id])
                )
                devices.move_group(chance.choice(groups), chance.choice([None, UNSET]))
        except Exception as error:  # noqa: BLE001 - whatever it is, the test says so
            failed.append(error)

    threads = [threading.Thread(target=arrange, args=(seed,)) for seed in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert not failed
    now = places(devices)
    found = [device for _, kinds in now for listed in kinds.values() for device in listed]
    assert sorted(found) == sorted(one.id for one in made)
    assert sorted(group for group, _ in now if group) == sorted(groups)
    for kind in ("input", "output"):
        assert places(devices, [kind]) == [(group, {kind: all_kinds[kind]}) for group, all_kinds in now]
    # Each has a place of its own among those it's listed with: none depends on which was made first
    for group in (None, *groups):
        for kind in ("input", "output"):
            listed = [one for one in devices.all(kind) if one.group_id == group]
            assert sorted(one.position for one in listed) == list(range(len(listed)))


def test_what_uses_a_device_is_listed_for_a_person_to_read(devices):
    sensor = add(devices, "input", "Chamber climate")
    relays = add(devices, "output", "Humidifier")
    other = add(devices, "output", "Fan")
    regulator = devices.add(
        "function",
        "test_regulator",
        name="Regulator",
        options={
            "measurement": {"measurement": sensor.measurements[0].id},
            "raise_output": {"channel": relays.channels[0].id},
            "also_watch": [{"measurement": sensor.measurements[1].id}, {"measurement": sensor.measurements[1].id}],
            "target": {"device": relays.id},
        },
    )
    switch = devices.add(
        "action", "test_switch", parent_id=regulator.id, options={"channel": {"channel": relays.channels[1].id}}
    )
    devices.update_channel(
        relays.channels[0].id, settings={"interlocks": [{"channel": other.channels[0].id, "wait": 0}]}
    )

    def lines(device):
        return [
            (line.name, line.kind, line.page_kind, line.page_id, line.enabled, line.what_for, line.target)
            for line in devices.used_by_lines(device.id)
        ]

    # One line for each user, option and measurement: the option as its page calls it, and a
    # measurement that's chosen twice in a list once. Deactivated ones too.
    assert lines(sensor) == [
        ("Regulator", "function", "function", regulator.id, False, "Measurement", "Temperature"),
        ("Regulator", "function", "function", regulator.id, False, "Also watch", "Air humidity"),
    ]
    # An Action is shown on the page of the device it belongs to. Channels that are never on together
    # are a use too.
    assert lines(relays) == [
        ("Regulator", "function", "function", regulator.id, False, "Output to raise", "Relay"),
        ("Regulator", "function", "function", regulator.id, False, "Target", ""),
        ("Test switch (Regulator)", "action", "function", regulator.id, False, "Channel", "Channel 1"),
        ("Fan: Relay", "output", "output", other.id, False, "never on together with", "Relay"),
    ]
    assert [line.interlock for line in devices.used_by_lines(relays.id)] == [False, False, False, True]
    # The channel, and the Function that asks: what the order of Functions on a channel is made from
    assert [(line.channel_id, line.function_id, line.function_name) for line in devices.used_by_lines(relays.id)] == [
        (relays.channels[0].id, regulator.id, "Regulator"),
        (None, regulator.id, "Regulator"),
        (relays.channels[1].id, regulator.id, "Regulator"),
        (None, None, ""),
    ]
    assert lines(other) == [
        ("Humidifier: Relay", "output", "output", relays.id, False, "never on together with", "Relay")
    ]
    # What reads a measurement asks nothing of the device, and the line says that it is one
    assert [line.measurement for line in devices.used_by_lines(sensor.id)] == [True, True]
    assert [line.measurement for line in devices.used_by_lines(relays.id)] == [False, False, False, False]
    devices.add(
        "function",
        "test_regulator",
        name="Watcher",
        options={"also_watch": [{"measurement": other.measurements[0].id}]},
    )
    (reads,) = [line for line in devices.used_by_lines(other.id) if line.name == "Watcher"]
    assert (reads.measurement, reads.channel_id, reads.function_name) == (True, None, "Watcher")
    assert lines(regulator) == [] and lines(switch) == []
    with pytest.raises(NotFound):
        devices.used_by_lines("no-such-device")


def test_the_functions_that_use_a_channel_are_put_in_an_order(devices):
    relays = add(devices, "output", "Humidifier")
    relay = relays.channels[0]
    first, second = (add(devices, "function", name) for name in ("Day", "Night"))
    assert relay.settings["order"] == []
    before = relays.updated_at
    saved = devices.update_channel(relay.id, settings={"order": [second.id, first.id]})
    assert saved.channels[0].settings["order"] == [second.id, first.id]
    # As with a channel's other settings, the daemon takes it up without starting the Output again
    assert saved.updated_at == before
    for bad, message in (
        ([first.id, first.id], "A Function is in the order once"),
        ("first", "The order is a list of Functions, by their IDs"),
        ([1], "The order is a list of Functions, by their IDs"),
        ([first.id, relays.id], "The order has something that isn't a Function"),
        (["no-such-function"], "The order has something that isn't a Function"),
    ):
        with pytest.raises(ServiceError, match=message):
            devices.update_channel(relay.id, settings={"order": bad})
    # A Function that's deleted isn't kept in it at the next save
    devices.delete(second.id)
    assert devices.update_channel(relay.id, settings={"min_on": 5}).channels[0].settings["order"] == [first.id]
    assert devices.update_channel(relay.id, settings={"order": []}).channels[0].settings["order"] == []
