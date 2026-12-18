"""The units a user added, read from the settings database."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from mycodo.db import models
from mycodo.units.builtin import DIMENSIONS
from mycodo.units.registry import Units
from mycodo.units.types import Kind, Unit


def load_units(session: Session) -> Units:
    """The built-in units and kinds with the user's own kinds, units and conversions."""
    rows = list(session.scalars(select(models.Unit).order_by(models.Unit.key)))
    units = [Unit(row.key, row.name, row.symbol) for row in rows]
    kinds = []
    for kind in session.scalars(select(models.MeasurementKind).order_by(models.MeasurementKind.key)):
        # The units of its dimension: the built-in ones, then the user's
        built_in = DIMENSIONS[kind.dimension].units if kind.dimension in DIMENSIONS else ()
        own = tuple(row.key for row in rows if row.dimension == kind.dimension)
        kinds.append(Kind(kind.key, kind.name, kind.dimension, built_in + own or ("none",)))
    conversions = [
        (row.from_unit, row.to_unit, row.expression) for row in session.scalars(select(models.Conversion))
    ]
    return Units(kinds=kinds, units=units, conversions=conversions)
