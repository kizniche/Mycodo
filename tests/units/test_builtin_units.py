"""The units and kinds that come with Mycodo."""

import re

import pint
import pytest

from mycodo.units import DIMENSIONS, KINDS, UNITS, Units

units = Units()

# What Pint calls each unit that converts to others
PINT = {
    "celsius": "degC",
    "fahrenheit": "degF",
    "kelvin": "kelvin",
    "decimal": "dimensionless",
    "percent": "percent",
    "ppt": "permille",
    "ppm": "ppm",
    "ppb": "ppb",
    "pascal": "pascal",
    "hectopascal": "hectopascal",
    "kilopascal": "kilopascal",
    "psi": "psi",
    "centimeter_of_water": "cmH2O",
    "meter": "meter",
    "centimeter": "centimeter",
    "millimeter": "millimeter",
    "foot": "foot",
    "meter_per_second": "meter / second",
    "mile_per_hour": "mile / hour",
    "knot": "knot",
    "meter_per_second_squared": "meter / second ** 2",
    "g_force": "standard_gravity",
    "hertz": "hertz",
    "kilohertz": "kilohertz",
    "megahertz": "megahertz",
    "microsecond": "microsecond",
    "second": "second",
    "minute": "minute",
    "hour": "hour",
    "day": "day",
    "kilobyte": "kilobyte",
    "megabyte": "megabyte",
    "gigabyte": "gigabyte",
    "volt": "volt",
    "millivolt": "millivolt",
    "ampere": "ampere",
    "milliampere": "milliampere",
    "liter": "liter",
    "milliliter": "milliliter",
    "kilogram": "kilogram",
    "gram": "gram",
    "liter_per_second": "liter / second",
    "liter_per_minute": "liter / minute",
    "liter_per_hour": "liter / hour",
    "microsiemens_per_centimeter": "microsiemens / centimeter",
    "millisiemens_per_centimeter": "millisiemens / centimeter",
}


@pytest.fixture(scope="module")
def ureg():
    registry = pint.UnitRegistry()
    # Pint has percent, permille and ppm, but no parts per billion
    registry.define("ppb = 1e-9")
    return registry


def test_every_unit_that_converts_is_checked_against_pint():
    assert set(PINT) == {key for key, unit in UNITS.items() if unit.group is not None}


@pytest.mark.parametrize("group", sorted({unit.group for unit in UNITS.values() if unit.group}))
def test_conversions_match_pint(ureg, group):
    members = [key for key, unit in UNITS.items() if unit.group == group]
    assert len(members) > 1
    for from_unit in members:
        for to_unit in members:
            for value in (0.0, 1.0, 37.5, -40.0, 101325.0):
                expected = ureg.Quantity(value, PINT[from_unit]).to(PINT[to_unit]).magnitude
                assert units.convert(value, from_unit, to_unit) == pytest.approx(expected, rel=1e-9, abs=1e-9), (
                    from_unit,
                    to_unit,
                    value,
                )


def test_keys_are_plain_like_a_users():
    for key in [*UNITS, *KINDS, *DIMENSIONS]:
        assert re.fullmatch("[a-z0-9_]+", key), key


def test_dimensions_are_stored_in_one_of_their_units_and_all_convert_to_it():
    for dimension in DIMENSIONS.values():
        assert dimension.storage_unit == dimension.units[0]
        for unit in dimension.units:
            assert units.conversion(unit, dimension.storage_unit).linear


def test_kinds_have_known_units_that_fit_their_dimension():
    for kind in KINDS.values():
        assert kind.units, kind.key
        for unit in kind.units:
            assert unit in UNITS, (kind.key, unit)
        if kind.dimension is not None:
            dimension = DIMENSIONS[kind.dimension]
            assert set(kind.units) <= set(dimension.units), kind.key
            for unit in kind.units:
                assert units.storage_unit(kind.key, unit) == dimension.storage_unit


def test_every_unit_is_offered_by_a_kind():
    offered = {unit for kind in KINDS.values() for unit in kind.units}
    assert set(UNITS) == offered


def test_names_and_symbols():
    assert (UNITS["celsius"].name, UNITS["celsius"].symbol) == ("Celsius", "°C")
    assert KINDS["temperature"].units[0] == "celsius"
    assert all(unit.name for unit in UNITS.values())
    assert all(kind.name for kind in KINDS.values())
