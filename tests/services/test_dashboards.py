"""The dashboard service: dashboards, their order, and the widgets on them."""

import pytest
from sqlalchemy import select, text

from mycodo.db import Reference
from mycodo.registry import InvalidOptions
from mycodo.services import DashboardService, DeviceService, InUse, NotFound, ServiceError, UserService
from mycodo.services import dashboards as limits


@pytest.fixture
def service(database, registry):
    return DashboardService(database, registry)


@pytest.fixture
def devices(database, registry, tmp_path):
    return DeviceService(database, registry, sys=tmp_path / "sys")


@pytest.fixture
def sensor(devices):
    return devices.add("input", "test_sensor", name="Climate")


def chosen(measurement, **more):
    return {"measurement": {"measurement": measurement.id}, **more}


def references(database):
    with database.read() as session:
        rows = session.scalars(select(Reference).order_by(Reference.option))
        return [(row.from_widget_id, row.option, row.to_measurement_id) for row in rows]


def test_dashboards_have_an_order(service):
    first, second, third = (service.add(name) for name in (" Tent ", "House", "Garden"))
    assert (first.name, first.row_height, first.widgets) == ("Tent", limits.ROW_HEIGHT, ())
    assert [one.name for one in service.all()] == ["Tent", "House", "Garden"]
    moved = service.move(third.id, None)
    assert (moved.dashboard.id, moved.after) == (third.id, second.id)
    assert [one.name for one in service.all()] == ["Garden", "Tent", "House"]
    assert service.move(third.id, first.id).after is None
    assert [one.name for one in service.all()] == ["Tent", "Garden", "House"]
    # After one that was deleted meanwhile: last
    service.delete(first.id)
    service.move(third.id, first.id)
    assert [one.name for one in service.all()] == ["House", "Garden"]
    with pytest.raises(NotFound):
        service.get(first.id)


def test_a_dashboards_name_and_the_height_of_its_rows(service):
    made = service.add("Tent")
    assert service.update(made.id, row_height=40).row_height == 40
    changed = service.update(made.id, name="Tent 2")
    assert (changed.name, changed.row_height) == ("Tent 2", 40)
    for height in (9, 101, True, 30.5):
        with pytest.raises(ServiceError, match="10 to 100 pixels"):
            service.update(made.id, row_height=height)
    for name in ("", "  ", "x" * 101):
        with pytest.raises(ServiceError, match="name"):
            service.update(made.id, name=name)
        with pytest.raises(ServiceError, match="name"):
            service.add(name)
    assert service.get(made.id) == changed


def test_there_is_an_end_to_how_many_there_can_be(service, monkeypatch):
    monkeypatch.setattr(limits, "DASHBOARDS_MOST", 2)
    monkeypatch.setattr(limits, "WIDGETS_MOST", 1)
    made = service.add("One")
    widget = service.add_widget(made.id, "text")
    for more in (lambda: service.add_widget(made.id, "text"), lambda: service.copy_widget(widget.id)):
        with pytest.raises(ServiceError, match="1 widgets at most"):
            more()
    service.copy(made.id)
    for more in (lambda: service.add("Three"), lambda: service.copy(made.id)):
        with pytest.raises(ServiceError, match="2 dashboards at most"):
            more()


def test_a_widget_is_checked_and_what_it_shows_is_known(service, devices, sensor, database):
    board = service.add("Tent")
    temperature, humidity, _ = sensor.measurements
    graph = service.add_widget(board.id, "graph", " Climate ", {"lines": [chosen(temperature), chosen(humidity)]})
    # Its defaults, and an ID for each item
    assert (graph.name, graph.x, graph.y, graph.width, graph.height) == ("Climate", 0, 0, 24, 13)
    assert (graph.options["length"], graph.options["length_unit"]) == (24, "hours")
    assert [line["drawn"] for line in graph.options["lines"]] == ["auto", "auto"]
    assert len({line["id"] for line in graph.options["lines"]}) == 2
    assert [one[2] for one in references(database)] == [temperature.id, humidity.id]
    # The next goes below it
    text = service.add_widget(board.id, "text", options={"text": "Hello"})
    assert (text.y, text.width, text.height) == (13, 12, 3)
    assert [one.id for one in service.get(board.id).widgets] == [graph.id, text.id]

    # An item that stays keeps its ID, and what isn't used any more isn't in the index
    kept = graph.options["lines"][1]
    changed = service.update_widget(graph.id, options={"length": 2, "lines": [kept]})
    assert changed.options["lines"][0]["id"] == kept["id"] and changed.name == "Climate"
    assert [one[2] for one in references(database)] == [humidity.id]

    for options, where in (
        ({"lines": [{"measurement": {"measurement": "gone"}}]}, "lines"),
        ({"length": 0}, "length"),
        ({"lines": [chosen(humidity, color="own", own_color="red")]}, "lines"),
        ({"length_unit": "fortnights"}, "length_unit"),
        ({"nonsense": 1}, "nonsense"),
    ):
        with pytest.raises(InvalidOptions) as refused:
            service.update_widget(graph.id, options=options)
        assert any(path.startswith(where) for path in refused.value.errors), refused.value.errors
    assert service.widget(graph.id) == changed
    with pytest.raises(NotFound, match="kind"):
        service.add_widget(board.id, "weather")


def test_a_device_that_a_dashboard_shows_can_be_deleted(service, devices, sensor):
    board = service.add("Tent")
    lines = [chosen(sensor.measurements[0], color="pink"), chosen(sensor.measurements[1])]
    graph = service.add_widget(board.id, "graph", "", {"lines": lines})
    assert [use.owner_name for use in devices.used_by(sensor.id)] == ["Graph (dashboard Tent)"] * 2
    with pytest.raises(InUse, match="Climate"):
        devices.delete(sensor.id)
    devices.delete(sensor.id, clear_uses=True)
    # The lines stay as they were set up, without a measurement: the page asks for another
    left = service.widget(graph.id).options
    assert [(one["measurement"], one["color"]) for one in left["lines"]] == [(None, "pink"), (None, "auto")]
    # Which is no reason to refuse its other settings
    assert service.update_widget(graph.id, options=left | {"length": 3}).options["length"] == 3


def test_a_widget_of_a_deleted_device_or_channel_asks_for_another(service, devices, sensor):
    board = service.add("Tent")
    lights = [
        {"shows": "device", "device": {"device": sensor.id}},
        {"shows": "value", **chosen(sensor.measurements[0])},
    ]
    watched = service.add_widget(board.id, "device", "", {"device": {"device": sensor.id}})
    lit = service.add_widget(board.id, "indicator", "", {"lights": lights})
    devices.delete(sensor.id, clear_uses=True)
    assert service.widget(watched.id).options["device"] is None
    assert [(one["device"], one["measurement"]) for one in service.widget(lit.id).options["lights"]] == [
        (None, None)
    ] * 2


def test_widgets_are_arranged_together(service):
    board, other = service.add("Tent"), service.add("House")
    first, second = service.add_widget(board.id, "text"), service.add_widget(board.id, "text")
    elsewhere = service.add_widget(other.id, "text")
    service.arrange(
        board.id, {first.id: (0, 5, 6, 2), second.id: (18, 0, 6, 4), elsewhere.id: (1, 1, 1, 1), "x": (0, 0, 1, 1)}
    )
    assert [(one.id, one.x, one.y, one.width, one.height) for one in service.get(board.id).widgets] == [
        (second.id, 18, 0, 6, 4),
        (first.id, 0, 5, 6, 2),
    ]
    assert service.widget(elsewhere.id) == elsewhere
    before = service.get(board.id)
    for place in ((0, 0, 0, 1), (0, 0, 1, 0), (-1, 0, 1, 1), (20, 0, 5, 1), (0, 2000, 1, 1), (0, 0, 1), (0, 0, 1.5, 1)):
        with pytest.raises(ServiceError):
            service.arrange(board.id, {second.id: (0, 0, 1, 1), first.id: place})
    assert service.get(board.id) == before
    # A name, options and a place are changed together or not at all
    with pytest.raises(ServiceError):
        service.update_widget(first.id, name="New", options={"text": "New"}, place=(30, 0, 1, 1))
    assert service.widget(first.id).name == ""


def test_a_phone_shows_them_in_an_order_of_its_own(service, database):
    made = service.add("Tent")
    # On the grid: A and B beside each other, C below
    places = {"A": (0, 0, 8, 4), "B": (8, 0, 8, 4), "C": (0, 4, 8, 4)}
    a, b, c = (service.add_widget(made.id, "text", name, place=place) for name, place in places.items())
    now = service.get(made.id)
    assert now.phone_order == [a.id, b.id, c.id] and not now.phone_own
    # Without one of its own it follows the grid
    service.arrange(made.id, {b.id: (0, 8, 8, 4)})
    assert service.get(made.id).phone_order == [a.id, c.id, b.id]
    # With one it stays. The first place is a place too, and what isn't there is passed over.
    now = service.arrange_phone(made.id, order=[b.id, "gone", a.id, c.id])
    assert now.phone_order == [b.id, a.id, c.id] and now.phone_own
    service.arrange(made.id, {b.id: (0, 0, 8, 4), a.id: (0, 9, 8, 4)})
    assert service.get(made.id).phone_order == [b.id, a.id, c.id]
    # A new one is last, and shown
    d = service.add_widget(made.id, "text", "D")
    assert service.get(made.id).phone_order == [b.id, a.id, c.id, d.id]

    now = service.arrange_phone(made.id, hidden={a.id: True}, heights={b.id: 300, c.id: 50})
    found = {one.name: (one.phone_height, one.phone_hidden) for one in now.widgets}
    assert found == {"A": (None, True), "B": (300, False), "C": (50, False), "D": (None, False)}
    assert now.phone_order == [b.id, a.id, c.id, d.id]
    for height in (49, 2001, 60.5, True, "60"):
        with pytest.raises(ServiceError, match="50 to 2000 pixels"):
            service.arrange_phone(made.id, hidden={b.id: True}, heights={c.id: height})
    assert service.get(made.id) == now

    # One that's removed and put back is where it was, as it was
    was = service.delete_widget(b.id)
    back = service.put_back(was)
    assert (back.phone_position, back.phone_height) == (0, 300)
    assert service.get(made.id).phone_order == [back.id, a.id, c.id, d.id]
    # A copy of a dashboard has it all. That of a widget has its height, and is shown at the end.
    copied = service.copy(made.id)
    names = {one.id: one.name for one in copied.widgets}
    assert [names[one] for one in copied.phone_order] == ["B", "A", "C", "D"]
    assert [one.name for one in copied.widgets if one.phone_hidden] == ["A"]
    service.arrange_phone(made.id, hidden={back.id: True})
    twin = service.copy_widget(back.id)
    assert (twin.phone_position, twin.phone_height, twin.phone_hidden) == (None, 300, False)
    assert service.get(made.id).phone_order[-1] == twin.id

    # All automatic, and back to what it was. One that was added since stays, one that's gone is no trouble.
    was = service.phone_automatic(made.id)
    now = service.get(made.id)
    assert was.phone_own and not now.phone_own and now.phone_order == [one.id for one in now.widgets]
    with database.read() as session:
        # Nothing is kept of what's automatic: in the copy that's D
        assert session.execute(text("SELECT count(*) FROM widget WHERE phone IS NOT NULL")).scalar() == 3
    service.delete_widget(c.id)
    new = service.add_widget(made.id, "text", "New")
    now = service.put_back_phone(was)
    assert now.phone_order == [back.id, a.id, d.id, twin.id, new.id]
    assert next(one for one in now.widgets if one.id == back.id).phone_height == 300


def test_a_removed_one_doesnt_bring_back_an_order_thats_automatic_since(service):
    lone = service.add("Lone")
    first, second = (service.add_widget(lone.id, "text", name) for name in ("One", "Two"))
    service.arrange_phone(lone.id, order=[second.id, first.id], heights={second.id: 90})
    was = service.delete_widget(second.id)
    service.phone_automatic(lone.id)
    again = service.put_back(was)
    assert (again.phone_position, again.phone_height) == (None, 90)
    assert service.get(lone.id).phone_order == [first.id, again.id]


def test_copies_are_their_own(service, sensor, database):
    board = service.add("Tent")
    service.add("Last")
    graph = service.add_widget(board.id, "graph", "Climate", {"lines": [chosen(sensor.measurements[0])]})
    service.update(board.id, row_height=50)
    copied = service.copy(board.id)
    assert (copied.name, copied.row_height) == ("Tent (copy)", 50)
    assert [one.name for one in service.all()] == ["Tent", "Tent (copy)", "Last"]
    (widget,) = copied.widgets
    assert widget.id != graph.id and widget.options == graph.options
    assert len(references(database)) == 2
    again = service.copy_widget(graph.id)
    assert (again.x, again.y, again.name) == (0, 13, "Climate")
    service.update_widget(again.id, options={})
    assert service.widget(graph.id).options["lines"]
    service.delete(copied.id)
    assert [one[0] for one in references(database)] == [graph.id]
    was = service.delete_widget(graph.id)
    assert was == graph and references(database) == []
    with pytest.raises(NotFound):
        service.widget(graph.id)


def test_a_user_picks_the_page_after_a_login(service, database):
    users = UserService(database)
    kyle = users.create_first_admin("kyle", "correct horse")
    board = service.add("Tent")
    assert kyle.landing_page is None
    assert users.update(kyle.id, landing_page=board.id).landing_page == board.id
    with pytest.raises(NotFound):
        users.update(kyle.id, landing_page="gone")
    # It opens the first one once its own is gone
    service.delete(board.id)
    assert users.get(kyle.id).landing_page is None
    assert users.update(kyle.id, landing_page="overview").landing_page == "overview"


def test_a_widget_can_be_added_when_one_is_at_the_very_bottom(service):
    board = service.add("Tent")
    lowest = service.add_widget(board.id, "text", place=(0, limits.ROWS_MOST, 4, 3))
    assert service.add_widget(board.id, "text").y == limits.ROWS_MOST
    assert service.copy_widget(lowest.id).y == limits.ROWS_MOST


def test_a_widget_is_put_back_without_what_was_deleted_since(service, devices, sensor):
    board = service.add("Tent")
    other = devices.add("input", "test_sensor", name="Other")
    lines = [chosen(sensor.measurements[0], color="pink"), chosen(other.measurements[0])]
    marks = [chosen(sensor.measurements[0], from_value=20, to_value=23)]
    graph = service.add_widget(board.id, "graph", "Both", {"lines": lines, "marks": marks}, (2, 3, 8, 6))
    values = service.add_widget(board.id, "measurement", "", {"values": [chosen(sensor.measurements[1])]})
    was, others = service.delete_widget(graph.id), service.delete_widget(values.id)
    devices.delete(sensor.id)
    assert service.put_back(others).options["values"][0]["measurement"] is None
    back = service.put_back(was)
    assert (back.name, back.x, back.y, back.width, back.height) == ("Both", 2, 3, 8, 6)
    assert [one["measurement"] for one in back.options["lines"]] == [None, {"measurement": other.measurements[0].id}]
    assert back.options["lines"][0]["color"] == "pink"


def test_values_set_in_a_unit_are_emptied_when_the_measurement_gets_another(service, devices, sensor):
    """1.65 °C on the axis of a temperature isn't a pH of 1.65."""
    first, second = sensor.measurements[:2]
    board = service.add("Tent")
    lines = [chosen(first, axis_min=1, axis_max=3, name="Probe"), chosen(second, axis_min=10)]
    marks = [chosen(first, from_value=1.65, name="Middle"), chosen(second, from_value=50, to_value=60)]
    graph = service.add_widget(board.id, "graph", "", {"lines": lines, "marks": marks})
    plain = service.add_widget(board.id, "measurement", "", {"values": [chosen(first)]})
    hot = {"from_value": 30, "color": "red"}
    options = chosen(first, minimum=0, maximum=40, ranges=[hot])
    gauge = service.add_widget(board.id, "gauge", "", options)
    ranges = service.add_widget(board.id, "gauge", "Only ranges", chosen(first, ranges=[hot]))
    assert devices.dashboards_with_its_values(first.id) == [
        "Graph (dashboard Tent)", "Gauge (dashboard Tent)", "Only ranges (dashboard Tent)",
    ]  # fmt: skip

    linear = {"method": "linear", "kind": "ion_concentration", "unit": "ph"}
    linear |= {"from_min": 0, "from_max": 3.3, "to_min": 0, "to_max": 14, "invert": False}
    devices.update_measurements(sensor.id, {first.id: {"rescale": linear}})
    options = service.widget(graph.id).options
    assert (options["lines"][0]["axis_min"], options["lines"][0]["axis_max"]) == (None, None)
    assert options["lines"][0]["name"] == "Probe" and options["lines"][0]["measurement"] == {"measurement": first.id}
    assert options["marks"][0]["from_value"] is None and options["marks"][0]["name"] == "Middle"
    # Those of another measurement stay
    assert options["lines"][1]["axis_min"] == 10
    assert (options["marks"][1]["from_value"], options["marks"][1]["to_value"]) == (50, 60)
    # A gauge has them beside its measurement, and in its ranges
    emptied = service.widget(gauge.id).options
    assert (emptied["minimum"], emptied["maximum"], emptied["ranges"][0]["from_value"]) == (None, None, None)
    assert service.widget(ranges.id).options["ranges"][0]["from_value"] is None
    assert emptied["ranges"][0]["color"] == "red" and emptied["measurement"] == {"measurement": first.id}
    assert service.widget(plain.id).options == plain.options
    assert devices.dashboards_with_its_values(first.id) == []
    # In the unit it has now, other factors change nothing of what's set
    service.update_widget(graph.id, options=options | {"marks": [chosen(first, from_value=7)]})
    devices.update_measurements(sensor.id, {first.id: {"rescale": linear | {"to_max": 13}}})
    assert service.widget(graph.id).options["marks"][0]["from_value"] == 7
