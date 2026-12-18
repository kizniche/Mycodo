"""The tables: defaults, what the database refuses, and what a delete takes with it or is refused for."""

import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.exc import IntegrityError, StatementError

from mycodo.db import Channel, Device, DeviceKind, DeviceState, Measurement, Reference


def count(session, model):
    return session.scalar(select(func.count()).select_from(model))


def test_a_new_device_gets_an_id_times_and_defaults(database, add_input):
    before = datetime.now(UTC)
    with database.write() as session:
        device_id = add_input(session).id
    with database.read() as session:
        device = session.get(Device, device_id)
        assert str(uuid.UUID(device.id)) == device.id
        assert device.enabled is False
        assert device.log_level == "info"
        assert device.options == {}
        assert device.position == 0
        assert device.module_options_version == 1
        assert device.parent is None
        assert before <= device.created_at <= datetime.now(UTC)
        assert device.updated_at.tzinfo is UTC
        assert [channel.number for channel in device.channels] == [0]
        (measurement,) = device.measurements
        assert measurement.enabled is True
        assert measurement.channel is device.channels[0]
        assert measurement.transform is None
        assert measurement.display_unit is None


def test_options_are_stored_as_given(database, add_input):
    options = {"i2c_bus": 1, "i2c_address": "0x76", "nested": {"list": [1, 2.5, None, "x"]}}
    transform = {"type": "linear", "from": [0, 10], "to": [0, 20], "invert": False}
    with database.write() as session:
        device = add_input(session)
        device.options = options
        device.measurements[0].transform = transform
        device.state.append(DeviceState(key="calibration", value=[1.5, {"slope": 2}]))
        device_id = device.id
    with database.read() as session:
        device = session.get(Device, device_id)
        assert device.options == options
        assert device.measurements[0].transform == transform
        assert device.state[0].value == [1.5, {"slope": 2}]


def test_no_transform_is_stored_as_null(database, add_input):
    with database.write() as session:
        add_input(session)
    with database.read() as session:
        assert session.execute(text("SELECT count(*) FROM measurement WHERE transform IS NULL")).scalar() == 1


def test_updated_at_changes_when_a_device_changes(database, add_input):
    with database.write() as session:
        device = add_input(session)
        device.updated_at = device.created_at = datetime.now(UTC) - timedelta(hours=1)
        device_id = device.id
    with database.write() as session:
        session.get(Device, device_id).name = "Renamed"
    with database.read() as session:
        device = session.get(Device, device_id)
        assert device.updated_at - device.created_at > timedelta(minutes=59)


def test_times_are_stored_in_utc(database, add_input):
    in_another_zone = datetime(2026, 12, 18, 9, 30, tzinfo=timezone(timedelta(hours=-5)))
    with database.write() as session:
        device = add_input(session)
        device.created_at = in_another_zone
        device_id = device.id
    with database.read() as session:
        created_at = session.get(Device, device_id).created_at
        assert created_at == in_another_zone
        assert (created_at.tzinfo, created_at.hour) == (UTC, 14)
        assert session.execute(text("SELECT created_at FROM device")).scalar().startswith("2026-12-18 14:30:00")


def test_a_time_without_a_time_zone_is_refused(database, add_input):
    with pytest.raises(StatementError, match="time zone"), database.write() as session:
        add_input(session).created_at = datetime(2026, 12, 18, 9, 30)


@pytest.mark.parametrize(
    ("changes", "constraint"),
    [
        ({"kind": "sensor"}, "ck_device_kind"),
        ({"log_level": "verbose"}, "ck_device_log_level"),
        ({"period": 0}, "ck_device_period_above_zero"),
        ({"period": -5}, "ck_device_period_above_zero"),
        ({"start_offset": -1}, "ck_device_start_offset_not_negative"),
        ({"kind": DeviceKind.ACTION}, "ck_device_only_actions_have_a_parent"),
    ],
)
def test_the_database_refuses_a_device_that_makes_no_sense(database, changes, constraint):
    values = {"kind": DeviceKind.INPUT, "module": "BME280", "name": "Chamber climate"} | changes
    with pytest.raises(IntegrityError, match=constraint), database.write() as session:
        session.add(Device(**values))


def test_only_an_action_has_a_parent(database, add_function):
    with database.write() as session:
        function = add_function(session)
        function.actions.append(Device(kind=DeviceKind.ACTION, module="output_on_off", name="Turn the fan on"))
        function_id = function.id
    with database.read() as session:
        (action,) = session.get(Device, function_id).actions
        assert action.parent.id == function_id
    with pytest.raises(IntegrityError, match="only_actions_have_a_parent"), database.write() as session:
        session.add(Device(kind=DeviceKind.INPUT, module="BME280", name="Under a parent", parent_id=function_id))


def test_actions_come_back_in_their_order(database, add_function):
    with database.write() as session:
        function = add_function(session)
        for position, name in ((2, "third"), (0, "first"), (1, "second")):
            function.actions.append(Device(kind=DeviceKind.ACTION, module="pause", name=name, position=position))
        function_id = function.id
    with database.read() as session:
        assert [action.name for action in session.get(Device, function_id).actions] == ["first", "second", "third"]


def test_a_channel_number_is_used_once_per_device(database, add_input):
    with database.write() as session:
        first = add_input(session)
        second = add_input(session, name="Another sensor")
        second_id = second.id
        first_id = first.id
        assert second.channels[0].number == first.channels[0].number
    with pytest.raises(IntegrityError, match="UNIQUE"), database.write() as session:
        session.add(Channel(device_id=first_id, number=0))
    with database.write() as session:
        session.add(Channel(device_id=second_id, number=1))


def test_rows_must_belong_to_a_device_that_exists(database):
    with pytest.raises(IntegrityError, match="FOREIGN KEY"), database.write() as session:
        session.add(Channel(device_id=str(uuid.uuid4()), number=0))


def test_a_measurement_is_on_a_channel_of_its_own_device(database, add_input):
    with database.write() as session:
        first = add_input(session)
        second = add_input(session, name="Another sensor")
        first_id, other_channel_id = first.id, second.channels[0].id
    with pytest.raises(IntegrityError, match="FOREIGN KEY"), database.write() as session:
        session.add(
            Measurement(device_id=first_id, channel_id=other_channel_id, kind="humidity", source_unit="percent")
        )
    with database.write() as session:
        # Without a channel, and on its own device's channel
        first = session.get(Device, first_id)
        first.measurements.append(Measurement(kind="humidity", source_unit="percent"))
        first.channels[0].measurements.append(Measurement(device=first, kind="pressure", source_unit="Pa"))
    with database.read() as session:
        first = session.get(Device, first_id)
        assert [measurement.kind for measurement in first.channels[0].measurements] == ["temperature", "pressure"]
        assert len(first.measurements) == 3


@pytest.fixture
def chamber(database, add_input, add_function):
    """An Input with state and a Function with an Action, where the Function and its Action use the Input."""
    with database.write() as session:
        sensor = add_input(session)
        sensor.state.append(DeviceState(key="calibration", value={"offset": 0.5}))
        pid = add_function(session)
        action = Device(kind=DeviceKind.ACTION, module="output_on_off", name="Turn the fan on")
        pid.actions.append(action)
        session.flush()
        pid.references.append(Reference(option="measurement", to_measurement=sensor.measurements[0]))
        action.references.append(Reference(option="channel", to_channel=sensor.channels[0]))
        return {"sensor": sensor.id, "pid": pid.id, "action": action.id}


def delete_with_sql(session, device_id):
    """One DELETE: the database's delete rules do the rest."""
    session.execute(delete(Device).where(Device.id == device_id))


def delete_with_the_session(session, device_id):
    """The session deletes what it has loaded itself, and leaves the rest to the database."""
    device = session.get(Device, device_id)
    assert device.channels is not None and device.references is not None  # load some of it
    session.delete(device)


both_ways = pytest.mark.parametrize("delete_device", [delete_with_sql, delete_with_the_session])


@both_ways
def test_deleting_a_device_takes_everything_under_it(database, chamber, delete_device):
    with database.write() as session:
        delete_device(session, chamber["pid"])
    with database.read() as session:
        assert [device.id for device in session.scalars(select(Device))] == [chamber["sensor"]]
        assert count(session, Reference) == 0
    with database.write() as session:
        delete_device(session, chamber["sensor"])
    with database.read() as session:
        for model in (Device, Channel, Measurement, DeviceState, Reference):
            assert count(session, model) == 0


@both_ways
def test_deleting_a_device_is_refused_while_another_uses_it(database, chamber, delete_device):
    with pytest.raises(IntegrityError, match="FOREIGN KEY"), database.write() as session:
        delete_device(session, chamber["sensor"])
    with database.read() as session:
        sensor = session.get(Device, chamber["sensor"])
        assert (len(sensor.channels), len(sensor.measurements), len(sensor.state)) == (1, 1, 1)
        assert count(session, Reference) == 2


@pytest.mark.parametrize("target", ["to_device_id", "to_channel_id", "to_measurement_id"])
def test_each_kind_of_use_keeps_its_target(database, add_input, add_function, target):
    with database.write() as session:
        sensor = add_input(session)
        ids = {
            "to_device_id": sensor.id,
            "to_channel_id": sensor.channels[0].id,
            "to_measurement_id": sensor.measurements[0].id,
        }
        function = add_function(session)
        function.references.append(Reference(option="uses", **{target: ids[target]}))
        sensor_id = sensor.id
    with pytest.raises(IntegrityError, match="FOREIGN KEY"), database.write() as session:
        delete_with_sql(session, sensor_id)


@both_ways
def test_a_device_that_uses_its_own_measurements_can_be_deleted(database, add_input, delete_device):
    with database.write() as session:
        device = add_input(session)
        action = Device(kind=DeviceKind.ACTION, module="pause", name="Wait")
        device.actions.append(action)
        session.flush()
        device.references.append(Reference(option="own", to_measurement=device.measurements[0]))
        action.references.append(Reference(option="parent", to_device=device))
        action.references.append(Reference(option="channel", to_channel=device.channels[0]))
        device_id = device.id
    with database.write() as session:
        delete_device(session, device_id)
    with database.read() as session:
        assert count(session, Device) == 0
        assert count(session, Reference) == 0


def test_once_nothing_uses_it_a_device_can_be_deleted(database, chamber):
    with database.write() as session:
        session.get(Device, chamber["pid"]).references = []
        session.get(Device, chamber["action"]).references = []
    with database.write() as session:
        delete_with_sql(session, chamber["sensor"])
    with database.read() as session:
        assert [device.id for device in session.scalars(select(Device).order_by(Device.kind))] == [
            chamber["action"],
            chamber["pid"],
        ]


def test_used_by_is_one_query(database, chamber):
    with database.read() as session:
        sensor = session.get(Device, chamber["sensor"])
        used_by = session.execute(
            select(Device.name, Reference.option)
            .join(Reference, Reference.from_device_id == Device.id)
            .where(
                or_(
                    Reference.to_device_id == sensor.id,
                    Reference.to_channel_id.in_(select(Channel.id).where(Channel.device_id == sensor.id)),
                    Reference.to_measurement_id.in_(select(Measurement.id).where(Measurement.device_id == sensor.id)),
                )
            )
            .order_by(Device.name)
        ).all()
        assert used_by == [("Humidity PID", "measurement"), ("Turn the fan on", "channel")]


@pytest.mark.parametrize("targets", [(), ("to_device_id", "to_channel_id"), ("to_channel_id", "to_measurement_id")])
def test_a_reference_has_exactly_one_target(database, add_input, add_function, targets):
    with pytest.raises(IntegrityError, match="ck_reference_one_target"), database.write() as session:
        sensor = add_input(session)
        ids = {
            "to_device_id": sensor.id,
            "to_channel_id": sensor.channels[0].id,
            "to_measurement_id": sensor.measurements[0].id,
        }
        function = add_function(session)
        function.references.append(Reference(option="uses", **{name: ids[name] for name in targets}))


def test_an_option_refers_to_one_thing(database, chamber):
    with pytest.raises(IntegrityError, match="UNIQUE"), database.write() as session:
        session.add(Reference(from_device_id=chamber["pid"], option="measurement", to_device_id=chamber["sensor"]))


def test_deleting_a_channel_takes_its_measurements(database, add_input):
    with database.write() as session:
        device = add_input(session)
        session.execute(delete(Channel).where(Channel.device_id == device.id))
    with database.read() as session:
        assert count(session, Measurement) == 0
        assert count(session, Device) == 1
