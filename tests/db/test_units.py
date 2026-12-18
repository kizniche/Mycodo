"""The kinds of measurement, units and conversions a user adds."""

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from mycodo.db import Conversion, MeasurementKind, Unit


def test_a_user_adds_a_kind_a_unit_and_a_conversion(database):
    with database.write() as session:
        session.add(MeasurementKind(key="sap_flow", name="Sap flow", dimension="sap_flow"))
        session.add(Unit(key="g_per_h", name="Grams per hour", symbol="g/h", dimension="sap_flow"))
        session.add(Unit(key="kg_per_day", name="Kilograms per day", dimension="sap_flow"))
        session.add(Conversion(from_unit="g_per_h", to_unit="kg_per_day", expression="x * 24 / 1000"))
    with database.read() as session:
        units = {unit.key: unit for unit in session.scalars(select(Unit))}
        assert (units["g_per_h"].symbol, units["kg_per_day"].symbol) == ("g/h", "")
        assert session.scalars(select(Conversion)).one().expression == "x * 24 / 1000"
        assert session.scalars(select(MeasurementKind)).one().dimension == "sap_flow"


@pytest.mark.parametrize("model", [MeasurementKind, Unit])
@pytest.mark.parametrize("key", ["", "Sap flow", "sap-flow", "SAP", "g/h", "µsv", "a b"])
def test_a_key_is_plain(database, model, key):
    with pytest.raises(IntegrityError, match="key_plain"), database.write() as session:
        session.add(model(key=key, name="Sap flow", dimension="sap_flow"))


@pytest.mark.parametrize("model", [MeasurementKind, Unit])
def test_a_key_is_used_once(database, model):
    with database.write() as session:
        session.add(model(key="sap_flow_2", name="Sap flow", dimension="sap_flow"))
    with pytest.raises(IntegrityError, match="UNIQUE"), database.write() as session:
        session.add(model(key="sap_flow_2", name="Another", dimension="sap_flow"))


def test_two_units_have_one_conversion_each_way(database):
    with database.write() as session:
        session.add(Conversion(from_unit="g_per_h", to_unit="kg_per_day", expression="x * 24 / 1000"))
        session.add(Conversion(from_unit="kg_per_day", to_unit="g_per_h", expression="x * 1000 / 24"))
    with pytest.raises(IntegrityError, match="UNIQUE"), database.write() as session:
        session.add(Conversion(from_unit="g_per_h", to_unit="kg_per_day", expression="x * 0.024"))
    with pytest.raises(IntegrityError, match="between_two_units"), database.write() as session:
        session.add(Conversion(from_unit="g_per_h", to_unit="g_per_h", expression="x"))
