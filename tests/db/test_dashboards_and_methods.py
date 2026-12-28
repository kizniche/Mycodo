"""Dashboards, widgets and methods, and what their options use."""

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from mycodo.db import Dashboard, Device, Method, MethodStep, MethodType, Reference, Widget


def count(session, model):
    return session.scalar(select(func.count()).select_from(model))


def add_dashboard(session, sensor=None):
    """A dashboard with a graph, which shows the sensor's measurement if one is given."""
    dashboard = Dashboard(name="Fruiting chamber")
    graph = Widget(module="graph", name="Climate", width=12, height=8)
    dashboard.widgets.append(graph)
    session.add(dashboard)
    session.flush()
    if sensor is not None:
        graph.references.append(Reference(option="measurements.0", to_measurement=sensor.measurements[0]))
    return dashboard


def test_a_new_dashboard_and_widget_get_defaults(database):
    with database.write() as session:
        dashboard_id = add_dashboard(session).id
    with database.read() as session:
        dashboard = session.get(Dashboard, dashboard_id)
        assert (dashboard.position, dashboard.locked, dashboard.options) == (0, False, {})
        (widget,) = dashboard.widgets
        assert (widget.x, widget.y, widget.width, widget.height) == (0, 0, 12, 8)
        assert (widget.options, widget.module_options_version) == ({}, 1)


@pytest.mark.parametrize(
    ("changes", "constraint"),
    [
        ({"width": 0}, "ck_widget_size_above_zero"),
        ({"height": -1}, "ck_widget_size_above_zero"),
        ({"x": -1}, "ck_widget_position_not_negative"),
        ({"y": -1}, "ck_widget_position_not_negative"),
    ],
)
def test_a_widget_has_a_place_and_a_size(database, changes, constraint):
    values = {"module": "graph", "width": 12, "height": 8} | changes
    with pytest.raises(IntegrityError, match=constraint), database.write() as session:
        session.add(Dashboard(name="Fruiting chamber", widgets=[Widget(**values)]))


def test_a_widget_keeps_what_it_shows_from_being_deleted(database, add_input):
    with database.write() as session:
        sensor = add_input(session)
        dashboard_id = add_dashboard(session, sensor).id
        sensor_id = sensor.id
    with pytest.raises(IntegrityError, match="FOREIGN KEY"), database.write() as session:
        session.execute(delete(Device).where(Device.id == sensor_id))
    # Deleting the dashboard takes its widgets and what they used, which frees the sensor
    with database.write() as session:
        session.execute(delete(Dashboard).where(Dashboard.id == dashboard_id))
    with database.read() as session:
        assert (count(session, Widget), count(session, Reference)) == (0, 0)
    with database.write() as session:
        session.execute(delete(Device).where(Device.id == sensor_id))


def test_a_method_has_a_known_type(database):
    with pytest.raises(IntegrityError, match="ck_method_type"), database.write() as session:
        session.add(Method(type="daily", name="Daily"))


def test_a_methods_steps_come_back_in_order_and_go_with_it(database):
    with database.write() as session:
        method = Method(type=MethodType.PROGRAM, name="Ramp up")
        for position, setpoint in ((1, 25), (0, 20), (2, 30)):
            method.steps.append(MethodStep(position=position, options={"setpoint": setpoint}))
        session.add(method)
        session.flush()
        method_id = method.id
    with database.read() as session:
        method = session.get(Method, method_id)
        assert [step.options["setpoint"] for step in method.steps] == [20, 25, 30]
    with database.write() as session:
        session.execute(delete(Method).where(Method.id == method_id))
    with database.read() as session:
        assert count(session, MethodStep) == 0


def test_a_method_in_use_cant_be_deleted(database, add_function):
    with database.write() as session:
        ramp = Method(type=MethodType.PROGRAM, name="Ramp up")
        cascade = Method(type=MethodType.SCHEDULE, name="Ramp, then hold")
        session.add_all([ramp, cascade])
        session.flush()
        cascade.references.append(Reference(option="steps.0.method", to_method=ramp))
        pid = add_function(session)
        pid.references.append(Reference(option="method", to_method=cascade))
        ids = {"ramp": ramp.id, "cascade": cascade.id, "pid": pid.id}
    for name in ("ramp", "cascade"):
        with pytest.raises(IntegrityError, match="FOREIGN KEY"), database.write() as session:
            session.execute(delete(Method).where(Method.id == ids[name]))
    # In the order of use: the PID, then the method that used the other
    with database.write() as session:
        session.execute(delete(Device).where(Device.id == ids["pid"]))
        session.execute(delete(Method).where(Method.id == ids["cascade"]))
        session.execute(delete(Method).where(Method.id == ids["ramp"]))
    with database.read() as session:
        assert (count(session, Method), count(session, Reference)) == (0, 0)


def test_a_method_that_uses_itself_can_be_deleted(database):
    with database.write() as session:
        method = Method(type=MethodType.SCHEDULE, name="Repeat")
        session.add(method)
        session.flush()
        method.references.append(Reference(option="steps.0.method", to_method=method))
        method_id = method.id
    with database.write() as session:
        session.delete(session.get(Method, method_id))
    with database.read() as session:
        assert (count(session, Method), count(session, Reference)) == (0, 0)


def test_used_by_lists_devices_widgets_and_methods(database, add_input, add_function):
    with database.write() as session:
        sensor = add_input(session)
        add_dashboard(session, sensor)
        pid = add_function(session)
        pid.references.append(Reference(option="measurement", to_measurement=sensor.measurements[0]))
        measurement_id = sensor.measurements[0].id
    with database.read() as session:
        uses = session.scalars(select(Reference).where(Reference.to_measurement_id == measurement_id)).all()
        owners = sorted(
            (type(owner).__name__, owner.name, use.option)
            for use in uses
            for owner in (use.from_device, use.from_widget, use.from_method)
            if owner is not None
        )
        assert owners == [("Device", "Humidity PID", "measurement"), ("Widget", "Climate", "measurements.0")]


@pytest.mark.parametrize("owners", [(), ("device", "widget"), ("widget", "method"), ("device", "widget", "method")])
def test_a_reference_has_exactly_one_owner(database, add_input, add_function, owners):
    with pytest.raises(IntegrityError, match="ck_reference_one_owner"), database.write() as session:
        sensor = add_input(session)
        method = Method(type=MethodType.SCHEDULE, name="Day and night")
        session.add(method)
        dashboard = add_dashboard(session)
        ids = {
            "from_device_id": add_function(session).id,
            "from_widget_id": dashboard.widgets[0].id,
            "from_method_id": method.id,
        }
        chosen = {f"from_{name}_id": ids[f"from_{name}_id"] for name in owners}
        session.add(Reference(option="uses", to_device_id=sensor.id, **chosen))


def test_an_option_of_a_widget_or_method_refers_to_one_thing(database, add_input):
    with database.write() as session:
        sensor = add_input(session)
        widget_id = add_dashboard(session, sensor).widgets[0].id
        sensor_id = sensor.id
    with pytest.raises(IntegrityError, match="UNIQUE"), database.write() as session:
        session.add(Reference(from_widget_id=widget_id, option="measurements.0", to_device_id=sensor_id))
    with database.write() as session:
        session.add(Reference(from_widget_id=widget_id, option="measurements.1", to_device_id=sensor_id))
