"""Every unit and kind of measurement Mycodo knows, and the conversions between units."""

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from mycodo.expressions import Expression, ExpressionError
from mycodo.units.builtin import DIMENSIONS, KINDS, UNITS
from mycodo.units.types import Conversion, Kind, Unit, UnitError

# A user's conversion has to work for at least one of these, or it's refused
_PROBES = (0.0, 1.0, 2.5, 100.0, -7.0, 1e-3, 1e4)


class Units:
    """The built-in units and kinds, plus the ones a user added.

    Made once when a process starts (and again when a user changes theirs). A conversion is
    worked out the first time it's asked for and kept, so converting a value is a multiply and
    an add.
    """

    def __init__(
        self,
        kinds: Iterable[Kind] = (),
        units: Iterable[Unit] = (),
        conversions: Iterable[tuple[str, str, str]] = (),
    ) -> None:
        kinds, units, conversions = tuple(kinds), tuple(units), tuple(conversions)
        self._own = (kinds, units, conversions)
        self.dimensions = DIMENSIONS
        self.units = dict(UNITS)
        self.kinds = dict(KINDS)
        for unit in units:
            if unit.key in UNITS:
                raise UnitError(f"The unit {unit.key} comes with Mycodo and can't be replaced")
            self.units[unit.key] = unit
        for kind in kinds:
            if kind.key in KINDS:
                raise UnitError(f"The kind {kind.key} comes with Mycodo and can't be replaced")
            self.kinds[kind.key] = kind
        self._added: dict[tuple[str, str], Conversion] = {}
        for from_unit, to_unit, expression in conversions:
            self._added[from_unit, to_unit] = self._compile(from_unit, to_unit, expression)
        self._found: dict[tuple[str, str], Conversion] = {}

    def own(self) -> dict[str, list[list[Any]]]:
        """What the user added, as plain data: for a process that's given it by another (see ``with_own``)."""
        kinds, units, conversions = self._own
        return {
            "kinds": [[kind.key, kind.name, kind.dimension, list(kind.units)] for kind in kinds],
            "units": [[unit.key, unit.name, unit.symbol] for unit in units],
            "conversions": [list(conversion) for conversion in conversions],
        }

    @classmethod
    def with_own(cls, own: Mapping[str, Iterable[Sequence[Any]]]) -> "Units":
        return cls(
            kinds=[Kind(key, name, dimension, tuple(units)) for key, name, dimension, units in own["kinds"]],
            units=[Unit(key, name, symbol) for key, name, symbol in own["units"]],
            conversions=[(first, second, expression) for first, second, expression in own["conversions"]],
        )

    def unit(self, key: str) -> Unit:
        try:
            return self.units[key]
        except KeyError:
            raise UnitError(f"Unknown unit: {key}") from None

    def kind(self, key: str) -> Kind:
        try:
            return self.kinds[key]
        except KeyError:
            raise UnitError(f"Unknown kind of measurement: {key}") from None

    def reported_in(self, kind: str) -> tuple[str, ...]:
        """The units a measurement of a kind can be reported in: its own, or its dimension's, or any
        for a kind that has neither. Raises UnitError for an unknown kind."""
        found = self.kind(kind)
        if found.units:
            return found.units
        dimension = self.dimensions.get(found.dimension or "")
        return dimension.units if dimension is not None else tuple(self.units)

    def conversion(self, from_unit: str, to_unit: str) -> Conversion:
        """The conversion from one unit to another. Raises UnitError when there is none."""
        found = self._found.get((from_unit, to_unit))
        if found is None:
            found = self._find(self.unit(from_unit), self.unit(to_unit))
            if found is None:
                raise UnitError(f"There is no conversion from {from_unit} to {to_unit}")
            self._found[from_unit, to_unit] = found
        return found

    def convertible(self, from_unit: str, to_unit: str) -> bool:
        try:
            self.conversion(from_unit, to_unit)
        except UnitError:
            return False
        return True

    def convert(self, value: float, from_unit: str, to_unit: str) -> float:
        return self.conversion(from_unit, to_unit)(value)

    def storage_unit(self, kind: str, unit: str) -> str:
        """The unit a measurement's values are stored in.

        The storage unit of the kind's dimension (temperatures in celsius, whatever the sensor
        reports). A kind without a dimension, or a unit that doesn't convert to the dimension's
        storage unit, is stored as reported.
        """
        self.unit(unit)
        dimension = self.dimensions.get(self.kind(kind).dimension or "")
        if dimension is not None and self.convertible(unit, dimension.storage_unit):
            return dimension.storage_unit
        return unit

    def values_in(self, kind: str) -> str:
        """The unit that values of a kind are in where no sensor says one, as a method's: the storage unit of the
        unit a new measurement of the kind has. Raises UnitError for an unknown kind."""
        return self.storage_unit(kind, self.reported_in(kind)[0])

    def _find(self, source: Unit, target: Unit) -> Conversion | None:
        if source.key == target.key:
            return Conversion(source.key, target.key)
        if source.group is not None and source.group == target.group:
            return Conversion(
                source.key,
                target.key,
                factor=float(source.factor / target.factor),
                offset=float((source.offset - target.offset) / target.factor),
            )
        direct = self._direct(source.key, target.key)
        if direct is not None:
            return direct
        # One of the user's conversions, with a built-in one before or after it:
        # their unit to pascal is also their unit to psi
        for (first, second), added in self._added.items():
            for start, end in ((first, second), (second, first)):
                step = added if start == first else self._direct(start, end)
                if step is None:
                    continue
                if start == source.key and _same_group(self.units.get(end), target):
                    return _chain(step, self._find(self.units[end], target))
                if end == target.key and _same_group(source, self.units.get(start)):
                    return _chain(self._find(source, self.units[start]), step)
        return None

    def _direct(self, from_unit: str, to_unit: str) -> Conversion | None:
        """A conversion the user added, or the reverse of one when that's linear."""
        added = self._added.get((from_unit, to_unit))
        if added is not None:
            return added
        reverse = self._added.get((to_unit, from_unit))
        if reverse is not None and reverse.linear and reverse.factor != 0:
            return Conversion(from_unit, to_unit, factor=1 / reverse.factor, offset=-reverse.offset / reverse.factor)
        return None

    def _compile(self, from_unit: str, to_unit: str, expression: str) -> Conversion:
        for key in (from_unit, to_unit):
            self.unit(key)
        try:
            function = Expression(expression)
        except ExpressionError as error:
            raise UnitError(f"The conversion from {from_unit} to {to_unit} can't be used: {error}") from None
        linear = function.linear()
        if linear is not None:
            return Conversion(from_unit, to_unit, factor=linear[0], offset=linear[1])
        if not any(_works(function, probe) for probe in _PROBES):
            raise UnitError(f"The conversion from {from_unit} to {to_unit} can't be worked out for any value")
        return Conversion(from_unit, to_unit, function=function)


def _works(function: Expression, value: float) -> bool:
    try:
        function(value)
    except ExpressionError:
        return False
    return True


def _same_group(first: Unit | None, second: Unit | None) -> bool:
    return first is not None and second is not None and first.group is not None and first.group == second.group


def _chain(first: Conversion | None, second: Conversion | None) -> Conversion | None:
    """One conversion, then another."""
    if first is None or second is None:
        return None
    if first.linear and second.linear:
        return Conversion(
            first.from_unit,
            second.to_unit,
            factor=first.factor * second.factor,
            offset=first.offset * second.factor + second.offset,
        )
    return Conversion(first.from_unit, second.to_unit, function=lambda value: second(first(value)))
