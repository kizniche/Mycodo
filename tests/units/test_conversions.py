"""Converting values, storage units, and the units and conversions a user adds."""

import pytest

from mycodo.db import Conversion as ConversionRow
from mycodo.db import MeasurementKind as KindRow
from mycodo.db import Unit as UnitRow
from mycodo.units import Kind, Unit, UnitError, Units
from mycodo.units.database import load_units


@pytest.mark.parametrize(
    ("value", "from_unit", "to_unit", "result"),
    [
        (100, "celsius", "fahrenheit", 212),
        (-40, "fahrenheit", "celsius", -40),
        (0, "celsius", "kelvin", 273.15),
        (0, "kelvin", "fahrenheit", -459.67),
        (1013.25, "hectopascal", "pascal", 101325),
        (14.5, "psi", "kilopascal", 99.97398),
        (50, "percent", "decimal", 0.5),
        (800, "ppm", "percent", 0.08),
        (1, "foot", "centimeter", 30.48),
        (1, "day", "hour", 24),
        (1, "hour", "day", 1 / 24),
        (2, "gigabyte", "megabyte", 2000),
        (60, "liter_per_hour", "liter_per_minute", 1),
        (21.5, "celsius", "celsius", 21.5),
        (7, "ph", "ph", 7),
    ],
)
def test_convert(value, from_unit, to_unit, result):
    assert Units().convert(value, from_unit, to_unit) == pytest.approx(result)


def test_built_in_conversions_are_linear_and_kept():
    units = Units()
    conversion = units.conversion("celsius", "fahrenheit")
    assert conversion.linear
    assert (conversion.factor, conversion.offset) == (pytest.approx(1.8), pytest.approx(32))
    assert units.conversion("celsius", "fahrenheit") is conversion
    # Linear, so it can be applied to an average as well as to each value
    values = [18.0, 21.5, 25.0]
    assert conversion(sum(values) / 3) == pytest.approx(sum(conversion(value) for value in values) / 3)


def test_conversions_are_exact_where_the_numbers_are():
    units = Units()
    assert units.convert(100, "celsius", "fahrenheit") == 212.0
    assert units.convert(212, "fahrenheit", "celsius") == 100.0
    assert units.convert(0, "celsius", "kelvin") == 273.15
    assert units.convert(1, "hectopascal", "pascal") == 100.0
    conversion = units.conversion("celsius", "fahrenheit")
    assert (conversion.factor, conversion.offset) == (1.8, 32.0)


@pytest.mark.parametrize(("from_unit", "to_unit"), [("celsius", "percent"), ("lux", "full_spectrum"), ("ph", "volt")])
def test_units_of_different_things_dont_convert(from_unit, to_unit):
    units = Units()
    assert not units.convertible(from_unit, to_unit)
    with pytest.raises(UnitError, match="no conversion"):
        units.convert(1, from_unit, to_unit)


def test_unknown_units_and_kinds_are_errors():
    units = Units()
    with pytest.raises(UnitError, match="Unknown unit: furlong"):
        units.convert(1, "furlong", "meter")
    with pytest.raises(UnitError, match="Unknown kind"):
        units.storage_unit("mood", "percent")
    with pytest.raises(UnitError, match="Unknown unit"):
        units.storage_unit("temperature", "furlong")


@pytest.mark.parametrize(
    ("kind", "unit", "stored_in"),
    [
        ("temperature", "fahrenheit", "celsius"),
        ("dewpoint", "kelvin", "celsius"),
        ("humidity", "decimal", "percent"),
        ("co2", "percent", "ppm"),
        ("pressure", "psi", "pascal"),
        ("pulse_width", "microsecond", "second"),
        # Different things under one kind are each stored as reported
        ("light", "lux", "lux"),
        ("light", "infrared", "infrared"),
        ("radiation_dose_rate", "counts_per_minute", "counts_per_minute"),
        # A kind without a dimension, and a unit that doesn't fit the kind's
        ("color_temperature", "kelvin", "kelvin"),
        ("setpoint", "celsius", "celsius"),
        ("temperature", "percent", "percent"),
    ],
)
def test_storage_unit(kind, unit, stored_in):
    assert Units().storage_unit(kind, unit) == stored_in


@pytest.fixture
def sap_flow():
    """A user's kind with two units, and a conversion one way."""
    return Units(
        units=[Unit("g_per_h", "Grams per hour", "g/h"), Unit("kg_per_day", "Kilograms per day", "kg/d")],
        kinds=[Kind("sap_flow", "Sap flow", "sap_flow", ("g_per_h", "kg_per_day"))],
        conversions=[("g_per_h", "kg_per_day", "x * 24 / 1000")],
    )


def test_a_users_conversion_works_both_ways_when_its_linear(sap_flow):
    assert sap_flow.convert(500, "g_per_h", "kg_per_day") == pytest.approx(12)
    assert sap_flow.convert(12, "kg_per_day", "g_per_h") == pytest.approx(500)
    assert sap_flow.conversion("g_per_h", "kg_per_day").linear
    # Its dimension isn't a built-in one, so values are stored as reported
    assert sap_flow.storage_unit("sap_flow", "g_per_h") == "g_per_h"
    assert sap_flow.storage_unit("sap_flow", "kg_per_day") == "kg_per_day"


def test_a_users_conversion_that_isnt_linear_works_one_way():
    units = Units(
        units=[Unit("raw", "Raw reading")],
        conversions=[("raw", "percent", "100 - 100 / (1 + exp((x - 500) / 80))")],
    )
    conversion = units.conversion("raw", "percent")
    assert not conversion.linear
    assert conversion(500) == pytest.approx(50)
    assert not units.convertible("percent", "raw")
    # It continues into the units that percent converts to
    assert units.convert(500, "raw", "decimal") == pytest.approx(0.5)


@pytest.mark.parametrize("expression", ["round(x)", "floor(x)", "x // 1", "max(x, -100)", "min(x, 1000)"])
def test_rounding_and_clamping_arent_taken_for_linear(expression):
    units = Units(units=[Unit("raw", "Raw reading")], conversions=[("raw", "percent", expression)])
    conversion = units.conversion("raw", "percent")
    assert not conversion.linear
    assert conversion(2.6) == Units(units=[Unit("raw", "Raw")], conversions=[("raw", "percent", expression)]).convert(
        2.6, "raw", "percent"
    )
    assert conversion(5000) == (1000 if expression.startswith("min") else 5000)
    assert conversion(2.6) != 2.6 or expression.startswith(("max", "min"))
    # And so they have no reverse
    assert not units.convertible("percent", "raw")


def test_a_users_linear_conversion_keeps_the_numbers_typed():
    units = Units(units=[Unit("my_f", "My Fahrenheit")], conversions=[("celsius", "my_f", "x * 1.8 + 32")])
    conversion = units.conversion("celsius", "my_f")
    assert (conversion.factor, conversion.offset) == (1.8, 32.0)
    assert units.convert(100, "celsius", "my_f") == 212.0
    assert units.convert(212, "my_f", "celsius") == pytest.approx(100)


def test_a_conversion_with_rounding_to_decimals_works():
    units = Units(units=[Unit("raw", "Raw reading")], conversions=[("raw", "percent", "round(x / 10.23, 1)")])
    assert units.convert(512, "raw", "percent") == 50.0


def test_a_users_unit_reaches_the_units_its_conversion_leads_to():
    units = Units(
        units=[Unit("inch_of_mercury", "Inches of mercury", "inHg")],
        kinds=[Kind("barometer", "Barometer", "pressure", ("inch_of_mercury", "hectopascal"))],
        conversions=[("inch_of_mercury", "pascal", "x * 3386.389")],
    )
    assert units.convert(29.92, "inch_of_mercury", "hectopascal") == pytest.approx(1013.2, abs=0.1)
    assert units.convert(1013.25, "hectopascal", "inch_of_mercury") == pytest.approx(29.92, abs=0.01)
    assert units.conversion("psi", "inch_of_mercury").linear
    # So a measurement in it is stored in the dimension's unit like any other pressure
    assert units.storage_unit("barometer", "inch_of_mercury") == "pascal"


@pytest.mark.parametrize(
    "arguments",
    [
        {"units": [Unit("celsius", "My Celsius")]},
        {"kinds": [Kind("temperature", "My temperature", None, ("none",))]},
        {"conversions": [("celsius", "furlong", "x")]},
        {"conversions": [("celsius", "percent", "import os")]},
        {"conversions": [("celsius", "percent", "y * 2")]},
        # Never gives a number, whatever the value
        {"conversions": [("celsius", "percent", "sqrt(0 - x * x - 1)")]},
        {"conversions": [("celsius", "percent", "min(x)")]},
    ],
)
def test_a_users_additions_cant_replace_or_break_the_built_in_ones(arguments):
    with pytest.raises(UnitError):
        Units(**arguments)


def test_a_users_units_are_read_from_the_database(database):
    with database.write() as session:
        session.add(KindRow(key="sap_flow", name="Sap flow", dimension="sap_flow"))
        session.add(KindRow(key="barometer", name="Barometer", dimension="pressure"))
        session.add(KindRow(key="mood", name="Mood", dimension="mood"))
        session.add(UnitRow(key="g_per_h", name="Grams per hour", symbol="g/h", dimension="sap_flow"))
        session.add(UnitRow(key="kg_per_day", name="Kilograms per day", symbol="kg/d", dimension="sap_flow"))
        session.add(UnitRow(key="inch_of_mercury", name="Inches of mercury", symbol="inHg", dimension="pressure"))
        session.add(ConversionRow(from_unit="g_per_h", to_unit="kg_per_day", expression="x * 24 / 1000"))
        session.add(ConversionRow(from_unit="inch_of_mercury", to_unit="pascal", expression="x * 3386.389"))
    with database.read() as session:
        units = load_units(session)
    assert units.unit("g_per_h").symbol == "g/h"
    assert units.kind("sap_flow").units == ("g_per_h", "kg_per_day")
    assert units.kind("barometer").units == (*units.dimensions["pressure"].units, "inch_of_mercury")
    assert units.kind("mood").units == ("none",)
    assert units.convert(500, "g_per_h", "kg_per_day") == pytest.approx(12)
    assert units.storage_unit("barometer", "inch_of_mercury") == "pascal"
    assert units.kind("temperature").units[0] == "celsius"


def test_without_additions_the_database_gives_the_built_in_units(database):
    with database.read() as session:
        units = load_units(session)
    assert units.units.keys() == Units().units.keys()
    assert units.kinds.keys() == Units().kinds.keys()
