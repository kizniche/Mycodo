"""What the units package is made of."""

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction


class UnitError(ValueError):
    """An unknown unit or kind, or two units with no conversion between them."""


@dataclass(frozen=True, slots=True)
class Unit:
    key: str
    name: str
    # Shown next to values
    symbol: str = ""
    # Units of one group convert to each other: value * factor + offset is the value in the group's
    # base unit. Kept as exact fractions, so 100 celsius is exactly 212 fahrenheit.
    group: str | None = None
    factor: Fraction = Fraction(1)
    offset: Fraction = Fraction(0)


@dataclass(frozen=True, slots=True)
class Dimension:
    """Units for one thing that's measured, and the one of them its values are stored in."""

    key: str
    name: str
    storage_unit: str
    # The units its values can be shown in, the storage unit among them
    units: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Kind:
    """A kind of measurement: temperature, humidity, CO2."""

    key: str
    name: str
    # Its values are stored in this dimension's storage unit. Without one they're stored as reported.
    dimension: str | None
    # The units a module can report it in or a user can pick, the default first
    units: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Conversion:
    """How to get a value in one unit from a value in another. Call it with the value."""

    from_unit: str
    to_unit: str
    # A linear conversion is value * factor + offset, which can also be applied to an average,
    # a minimum or a maximum. Another kind has to be applied to every value before those.
    factor: float = 1.0
    offset: float = 0.0
    function: Callable[[float], float] | None = None

    @property
    def linear(self) -> bool:
        return self.function is None

    def __call__(self, value: float) -> float:
        if self.function is not None:
            return self.function(value)
        return value * self.factor + self.offset
