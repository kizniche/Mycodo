"""Where a setup used a piece of equipment that was deleted.

Deleting it emptied every option that named it, so nothing says any more what those were for. The Blueprint does: its
file has the answer to a question there. What's empty now is matched with that where it's clear which is which. For the
rest a person has to say.
"""

import copy
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from mycodo.registry import options as option_tools
from mycodo.registry.blueprints import referred

T = TypeVar("T")
_EMPTY: tuple[Any, ...] = (None, "", [], {})


@dataclass(frozen=True, slots=True)
class Gap:
    """An option that's empty since its equipment was deleted."""

    path: str
    # The question it was the answer to
    question: str
    # It wants what records the state of the channel, and not the channel
    state: bool = False
    # One of several measurements that a list is made of. It was taken out of it
    taken_out: bool = False


def asks(said: Any, questions: Collection[str]) -> tuple[str, bool] | None:
    """The question of these that a value in a file is the answer to, and whether it's for its state."""
    if isinstance(said, Mapping) and len(said) == 1:
        ((name, question),) = said.items()
        if name in ("answer", "state") and str(question) in questions:
            return str(question), name == "state"
    return None


def asks_inside(said: Any, questions: Collection[str]) -> bool:
    return bool(_all_asked(said, questions))


def gaps_in(said: Any, now: Any, questions: Collection[str], path: str = "") -> tuple[list[Gap], bool]:
    """What's empty of the options that a file sets to the answers of these questions, and whether there's more
    that's empty and can't be told apart.

    :param said: the options in the file
    :param now: as they are
    :param questions: those whose equipment was deleted
    """
    if (asked := asks(said, questions)) is not None:
        return ([Gap(path, *asked)] if now in _EMPTY else []), False
    if isinstance(said, Mapping):
        if referred(said) is not None or not isinstance(now, Mapping):
            return [], False
        found: list[Gap] = []
        unclear = False
        for name, one in said.items():
            inside, more = gaps_in(one, now.get(name), questions, f"{path}.{name}" if path else str(name))
            found, unclear = found + inside, unclear or more
        return found, unclear
    if not isinstance(said, list | tuple):
        return [], False
    if not any(isinstance(one, Mapping) and _plain(one) for one in said):
        # Several measurements: those that were deleted aren't in the list any more
        wanted = [(index, asks(one, questions)) for index, one in enumerate(said)]
        return [Gap(f"{path}.{index}", *asked, taken_out=True) for index, asked in wanted if asked is not None], False
    items = list(enumerate(now if isinstance(now, list) else []))
    wanting = [one for one in said if asks_inside(one, questions)]
    pairs, left = paired(wanting, items, lambda one, item: _alike(one, item[1]) and _empty(one, item[1], questions),
                         questions)  # fmt: skip
    gaps: list[Gap] = []
    for one, (index, item) in pairs:
        inside, more = gaps_in(one, item, questions, f"{path}.{index}")
        gaps, left = gaps + inside, left or more
    return gaps, left


def _empty(said: Any, now: Any, questions: Collection[str]) -> bool:
    gaps, unclear = gaps_in(said, now, questions)
    return bool(gaps) or unclear


def paired(
    said: Sequence[Mapping[str, Any]], there: Sequence[T], fits: Callable[[Mapping[str, Any], T], bool],
    questions: Collection[str],
) -> tuple[list[tuple[Mapping[str, Any], T]], bool]:  # fmt: skip
    """Each thing the file has with the one it became, and whether some can't be told apart. Several that look the
    same are only clear when they're all for the same question: a user can have put them in another order."""
    found: list[tuple[Mapping[str, Any], T]] = []
    unclear = False
    for one in said:
        those = [item for item in there if fits(one, item)]
        same = [other for other in said if any(fits(other, item) for item in those)]
        place = next(index for index, other in enumerate(same) if other is one) if those else 0
        if len(those) == len(same) > 0 and all(
            _all_asked(other, questions) == _all_asked(one, questions) for other in same
        ):
            found.append((one, those[place]))
        else:
            unclear = unclear or bool(those)
    return found, unclear


def _all_asked(said: Any, questions: Collection[str]) -> list[tuple[str, bool]]:
    """What a value in a file is the answers to, in their order."""
    if (asked := asks(said, questions)) is not None:
        return [asked]
    inside = said.values() if isinstance(said, Mapping) else said if isinstance(said, list | tuple) else ()
    return [asked for one in inside for asked in _all_asked(one, questions)]


def _plain(item: Mapping[str, Any]) -> bool:
    """Whether an item of a list has fields of its own, and isn't a reference by itself."""
    return referred(item) is None and set(item) not in ({"answer"}, {"state"})


def _alike(said: Mapping[str, Any], now: Any) -> bool:
    """Whether everything else that the file sets is as it was."""
    plain = {name: one for name, one in said.items() if not isinstance(one, Mapping | list | tuple)}
    return isinstance(now, Mapping) and all(now.get(name) == one for name, one in plain.items())


def fill(options: Mapping[str, Any], gaps: Sequence[Gap], chosen: Mapping[str, str], state: Mapping[str, str] | None,
         ) -> dict[str, Any]:  # fmt: skip
    """The options with another piece of equipment where there's nothing.

    :param chosen: {"measurement": id} or {"channel": id}
    :param state: for a channel, the measurement that records what it's at
    """
    filled = copy.deepcopy(dict(options))
    for gap in gaps:
        value = dict(chosen) if not gap.state else dict(state) if state is not None else None
        if value is None:
            continue
        if not gap.taken_out:
            option_tools.set_path(filled, gap.path, value)
            continue
        path, _, index = gap.path.rpartition(".")
        listed = list(option_tools.get_path(filled, path) or [])
        if value not in listed:
            listed.insert(min(int(index), len(listed)), value)
            option_tools.set_path(filled, path, listed)
    return filled
