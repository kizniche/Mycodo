"""A value of a measurement as it's shown and typed: in the unit its user has that measurement in.

What's stored is in the unit the measurement's values are stored in. A difference (2 above) is converted
without the offset, and something per unit (a gain, in percent per degree) the other way round.
"""

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from mycodo.units.registry import Units
from mycodo.units.types import UnitError

# The most digits a number is shown with, and the fewest that are tried
DIGITS = range(4, 13)


@dataclass(frozen=True)
class InUnit:
    """How one option's value is shown and typed."""

    # The unit's key, and what's said beside the field
    unit: str
    said: str
    out: Callable[[float], float] = float
    back: Callable[[float], float] = float

    def shown(self, value: Any) -> str:
        """A stored value as it's shown: with as many digits as say the same number, or four."""
        if value is None:
            return ""
        if isinstance(value, bool) or not isinstance(value, int | float):
            # What was typed and is no number: shown again as it was typed
            return str(value)
        try:
            shown = self.out(value)
        except (ArithmeticError, ValueError):
            return str(value)
        texts = [_text(shown, digits) for digits in DIGITS]
        return next((text for text in texts if self._is(text, value)), texts[0])

    def _is(self, text: str, value: float) -> bool:
        try:
            return math.isclose(self.back(float(text)), value, rel_tol=1e-11, abs_tol=1e-12)
        except (ArithmeticError, ValueError):
            return False

    def typed(self, text: str) -> Any:
        """What's stored for a typed number. What isn't one is given back as it is, for the options' check."""
        if not text:
            return None
        try:
            return self.back(float(text))
        except (ArithmeticError, ValueError):
            return text


def in_unit(option: Mapping[str, Any], units: Units, stored: str, shown: str) -> InUnit:
    """How the value of an option of type measurement_value is shown.

    :param stored: the unit the measurement's values are stored in
    :param shown: the unit it's shown in
    """
    difference, per = bool(option.get("difference")), bool(option.get("per"))
    try:
        out, back = units.conversion(stored, shown), units.conversion(shown, stored)
    except UnitError:
        shown = stored
        out = back = units.conversion(stored, stored)
    if (difference or per) and not (out.linear and back.linear):
        # A difference has no one value in a unit that isn't a straight line from the other
        shown = stored
        out = back = units.conversion(stored, stored)
    try:
        symbol = units.unit(shown).symbol
    except UnitError:
        symbol = shown
    said = str(option.get("unit") or ("per {unit}" if per else "{unit}")).replace("{unit}", symbol or "unit")
    if not symbol and not option.get("unit") and not per:
        said = ""
    if per:
        return InUnit(shown, said, lambda value: value * back.factor, lambda value: value * out.factor)
    if difference:
        return InUnit(shown, said, lambda value: value * out.factor, lambda value: value * back.factor)
    return InUnit(shown, said, out, back)


def _text(value: float, digits: int) -> str:
    text = f"{value:.{digits}g}"
    if "e" in text:
        text = f"{float(text):f}" if 1e-6 <= abs(value) < 1e15 else text
    return text.rstrip("0").rstrip(".") if "." in text and "e" not in text else text
