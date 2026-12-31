"""What's kept of the step a program is in, beside its time: a record's ``more``.

A step that counts by what's measured keeps here whether that was reached and is there now, a line where it stands
with what's measured, and every step the time that was added to it and which of its tasks were done. That a program
stands since Mycodo was off is here too: the next step begins without any of it.
"""

import dataclasses
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

# How a line that counts by what's measured stands on it: not placed yet; to go back to where the measurement is,
# if it's behind, after it stood for a while; and placed
NOT_YET, BACK, PLACED = "", "back", "placed"


def _number(found: Any) -> float | None:
    if isinstance(found, bool) or not isinstance(found, int | float) or not math.isfinite(found):
        return None
    return float(found)


def _names(found: Any) -> tuple[str, ...]:
    return tuple(one for one in found if isinstance(one, str)) if isinstance(found, list | tuple) else ()


@dataclass(frozen=True, slots=True)
class Own:
    """One of the program's values as a user set it."""

    # The value's ID, nothing for the program's own, and what it is. None: it gives nothing, so what goes by it is off.
    id: str
    value: float | bool | None
    # Until when, in seconds since 1970. None: until the step is over
    until: float | None = None
    # Set while the program was frozen: somebody is there and wants it now
    anyway: bool = False

    @classmethod
    def listed(cls, found: Any) -> tuple["Own", ...]:
        listed = []
        for one in found if isinstance(found, list | tuple) else ():
            if isinstance(one, Mapping) and isinstance(one.get("id"), str):
                value = one.get("value")
                value = value if isinstance(value, bool) else _number(value)
                listed.append(cls(one["id"], value, _number(one.get("until")), one.get("anyway") is True))
        return tuple(listed)


@dataclass(frozen=True, slots=True)
class Soak:
    # What's measured was at the step's value. It was as it has to be when it was told last, so the time up to the
    # next telling can count. And its time goes on now, to say so: in a line that isn't the same, which can stand as
    # far ahead as it may.
    reached: bool = False
    fits: bool = False
    on: bool = False
    # What it's to be: the step's value, or a line's two values and its length. Another one, since the program was
    # changed, isn't reached yet.
    of: tuple[float, ...] | None = None
    # Which value that is and on which side of it, where that's not the program's own and near it
    by: str = ""
    line: str = NOT_YET
    # What was measured last in this step, and when, in seconds since 1970
    seen: float | None = None
    seen_at: float | None = None
    # For how long it's away again. None: it isn't
    away: float | None = None
    # How long it waited to be reached, or a line to go on, and that this was longer than it should be
    waited: float = 0.0
    late: bool = False
    # Seconds that a user added to the step this time: to its length, and to the longest it can last. A step that waits
    # to be reached gets more of the second alone, or what's added would hold it up again once it's there. Below 0 is
    # what was taken away, which counts against what's added later: the longest is never less than the program says.
    added: float = 0.0
    longer: float = 0.0
    # It stands since Mycodo was off, for so many seconds if that's known. ``asks``: how long that was is still to
    # be found out, once the clock is right.
    cut: bool = False
    off: float | None = None
    asks: bool = False
    # It stands so since the step lasted the longest it can, or since a user stopped it, and not since Mycodo was off
    too_long: bool = False
    stopped: bool = False
    # Seconds that it stood since it was entered, frozen or cut, which its longest time doesn't count. And how much of
    # that it had when it was cut: None while it isn't.
    stood: float = 0.0
    spent: float | None = None
    # Its tasks that were done, by their IDs, and those that had come as the user gave the step more time: they stay
    done: tuple[str, ...] = ()
    came: tuple[str, ...] = ()
    # It waits at its end for a task to be done, and goes on once it is
    held: bool = False
    # What a user set for this step, this time only, in place of what the program says
    own: tuple[Own, ...] = ()

    @classmethod
    def of_more(cls, more: Mapping[str, Any]) -> "Soak":
        """From what's kept. What's missing or isn't what it should be has its default."""
        if not more:
            return NOTHING
        of = more.get("of")
        numbers = [_number(one) for one in of] if isinstance(of, list | tuple) else None
        line = more.get("line")
        return cls(
            reached=more.get("reached") is True,
            fits=more.get("fits") is True,
            on=more.get("on") is True,
            of=tuple(one for one in numbers if one is not None) if numbers else None,
            by=str(more.get("by") or ""),
            line=line if line in (BACK, PLACED) else NOT_YET,
            seen=_number(more.get("seen")),
            seen_at=_number(more.get("seen_at")),
            away=_number(more.get("away")),
            waited=max(_number(more.get("waited")) or 0.0, 0.0),
            late=more.get("late") is True,
            added=_number(more.get("added")) or 0.0,
            longer=_number(more.get("longer")) or 0.0,
            cut=more.get("cut") is True,
            off=_number(more.get("off")),
            asks=more.get("asks") is True,
            too_long=more.get("too_long") is True,
            stopped=more.get("stopped") is True,
            stood=max(_number(more.get("stood")) or 0.0, 0.0),
            spent=_number(more.get("spent")),
            done=_names(more.get("done")),
            came=_names(more.get("came")),
            held=more.get("held") is True,
            own=Own.listed(more.get("own")),
        )

    def more(self) -> dict[str, Any]:
        """To keep it: what isn't as it is at first."""
        kept = {}
        for each in dataclasses.fields(self):
            value = getattr(self, each.name)
            if each.name == "own":
                if value:
                    kept["own"] = [dataclasses.asdict(one) for one in value]
            elif value != each.default:
                kept[each.name] = list(value) if isinstance(value, tuple) else value
        return kept

    def going_on(self) -> "Soak":
        """After it stood for a while: what's measured has to be seen again before any time counts, and a line
        that's behind by then goes back to where that is."""
        return dataclasses.replace(
            self,
            fits=False,
            on=False,
            line=BACK if self.line == PLACED else self.line,
            seen=None,
            seen_at=None,
            away=None,
            cut=False,
            off=None,
            asks=False,
            too_long=False,
            stopped=False,
            spent=None,
        )

    def only_cut(self) -> "Soak":
        """In another program's step: only that it stands is still so."""
        return Soak(
            cut=self.cut,
            off=self.off,
            asks=self.asks,
            too_long=self.too_long,
            stopped=self.stopped,
            stood=self.stood,
            spent=self.spent,
        )


NOTHING = Soak()
