"""Units of measurement: what Mycodo stores values in, and converting between units.

Every measurement is stored in one unit per dimension (temperatures in celsius, pressures in
pascal), whatever unit the sensor reports or the user wants to see. A value is converted to the
storage unit when it's written and to a display unit when it's shown, so changing a display
unit never touches stored data.
"""

from mycodo.units.builtin import DIMENSIONS, KINDS, UNITS
from mycodo.units.database import load_units
from mycodo.units.registry import Units
from mycodo.units.types import Conversion, Dimension, Kind, Unit, UnitError

__all__ = [
    "DIMENSIONS",
    "KINDS",
    "UNITS",
    "Conversion",
    "Dimension",
    "Kind",
    "Unit",
    "UnitError",
    "Units",
    "load_units",
]
