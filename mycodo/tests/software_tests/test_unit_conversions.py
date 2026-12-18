# coding=utf-8
"""The built-in unit conversions (UNIT_CONVERSIONS) and how they reach the database."""
import pytest
from sqlalchemy import and_

from mycodo.config_devices_units import UNIT_CONVERSIONS
from mycodo.databases.models import Conversion, populate_db

CONVERSIONS = {(unit_from, unit_to): equation for unit_from, unit_to, equation in UNIT_CONVERSIONS}


def convert(equation, value):
    """As mycodo/inputs/sensorutils.py does it."""
    return eval(equation.replace('x', str(value)))


def test_each_pair_of_units_is_listed_once():
    assert len(CONVERSIONS) == len(UNIT_CONVERSIONS)


@pytest.mark.parametrize("unit_from,unit_to,equation", UNIT_CONVERSIONS)
def test_every_conversion_can_be_evaluated(unit_from, unit_to, equation):
    equation.encode('ascii')
    assert isinstance(convert(equation, 12.5), (int, float))


@pytest.mark.parametrize("unit_from,unit_to", [
    pair for pair in CONVERSIONS if (pair[1], pair[0]) in CONVERSIONS])
def test_converting_there_and_back_returns_the_value(unit_from, unit_to):
    there = convert(CONVERSIONS[(unit_from, unit_to)], 12.5)
    back = convert(CONVERSIONS[(unit_to, unit_from)], there)
    assert back == pytest.approx(12.5, rel=1e-6)


@pytest.mark.parametrize("unit_from,unit_to,value,expected", [
    ('h', 'day', 36, 1.5),
    ('day', 'h', 1.5, 36),
    ('K', 'F', 273.15, 32),
    ('GB', 'MB', 2, 2000),
])
def test_the_corrected_conversions(unit_from, unit_to, value, expected):
    assert convert(CONVERSIONS[(unit_from, unit_to)], value) == pytest.approx(expected)


def saved(unit_from, unit_to):
    return Conversion.query.filter(
        and_(Conversion.convert_unit_from == unit_from,
             Conversion.convert_unit_to == unit_to)).first()


def test_a_built_in_conversion_saved_with_an_old_equation_is_corrected(app):
    with app.app_context():
        populate_db()
        # A database created before the equations were corrected
        for unit_from, unit_to, old in [('h', 'day', 'x*60*24'),
                                        ('GB', 'MB', 'X*1000'),
                                        ('K', 'F', u'(x*9/5)−459.67')]:
            conversion = saved(unit_from, unit_to)
            assert conversion.protected
            conversion.equation = old
            conversion.save()
        # A user's own conversion isn't touched
        own = Conversion(convert_unit_from='h', convert_unit_to='week',
                         equation='x*60*24', protected=False)
        own.save()
        count = Conversion.query.count()

        populate_db()

        assert saved('h', 'day').equation == 'x/24'
        assert saved('GB', 'MB').equation == 'x*1000'
        assert saved('K', 'F').equation == '(x*9/5)-459.67'
        assert saved('h', 'week').equation == 'x*60*24'
        assert Conversion.query.count() == count


def test_a_users_conversion_for_a_built_in_pair_is_kept(app):
    with app.app_context():
        populate_db()
        conversion = saved('h', 'day')
        conversion.protected = False
        conversion.equation = 'x/24.0'
        conversion.save()

        populate_db()

        assert saved('h', 'day').equation == 'x/24.0'
