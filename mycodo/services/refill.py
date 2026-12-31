"""Where a setup used a piece of equipment that was deleted.

Deleting it emptied every option that named it, so nothing says any more what those were for. The Blueprint does: with
the answers it had, its file says how everything was. That's laid beside how it is now. An empty option is only taken
for one of the file's when nothing else can be meant: the wrong sensor would be worse than none. What isn't clear is
named, and a person has to say.
"""

import copy
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from mycodo.registry import options as option_tools
from mycodo.registry.blueprints import referred

_EMPTY: tuple[Any, ...] = (None, "", [], {})


@dataclass(frozen=True, slots=True)
class Given:
    """In what's expected: a value that a user gave as an answer. It may be another one by now."""

    value: Any


@dataclass(frozen=True, slots=True)
class Wanted:
    """In what's expected: the equipment that a question had, which was deleted."""

    # "": it isn't a question's, but another device of the setup that was deleted
    question: str
    # What records the state of the channel, and not the channel
    state: bool = False


@dataclass(frozen=True, slots=True)
class Gap:
    """An option that's empty since its equipment was deleted."""

    path: str
    wanted: Wanted
    # One of several measurements that a list is made of. It was taken out of it
    taken_out: bool = False


@dataclass
class Missing:
    gaps: list[Gap] = field(default_factory=list)
    # The questions of what may be missing too, and can't be told apart
    unclear: set[str] = field(default_factory=set)


def missing(expected: Any, now: Any, path: str = "") -> Missing:
    """What's empty of what's expected.

    :param expected: options as the file and the answers had them, with Wanted for what was deleted
    :param now: as they are
    """
    found = Missing()
    if isinstance(expected, Wanted):
        found.gaps += [Gap(path, expected)] if now in _EMPTY else []
    elif _is_item(expected):
        inside = [
            missing(one, now.get(name), f"{path}.{name}" if path else str(name))
            for name, one in (expected.items() if isinstance(now, Mapping) else ())
        ]
        for part in inside:
            found.gaps += part.gaps
            found.unclear |= part.unclear
    elif isinstance(expected, list) and not any(_is_item(one) for one in expected):
        # Several measurements: those that were deleted aren't in the list any more
        found.gaps += [
            Gap(f"{path}.{index}", one, taken_out=True) for index, one in enumerate(expected) if isinstance(one, Wanted)
        ]
    elif isinstance(expected, list):
        items = now if isinstance(now, list) else []
        pairs, unclear = paired(expected, items)
        found.unclear |= {question for one in unclear.values() for question in one}
        for one, index in pairs:
            inner = missing(one, items[index], f"{path}.{index}")
            found.gaps += inner.gaps
            found.unclear |= inner.unclear
    return found


def paired(
    expected: Sequence[Mapping[str, Any]], there: Sequence[Any], kind: str = ""
) -> tuple[list[tuple[Mapping[str, Any], int]], dict[int, set[str]]]:
    """Each thing that lacks what was deleted, with which of those there it is. And of the rest, which may lack
    something, with the questions it can be for.

    :param kind: the field that says what can never have been another one
    """
    pairs, taken = [], set[int]()
    lacking = [one for one in expected if any(_wanted(one))]
    for one in lacking:
        index = _which(one, expected, there)
        if index is not None and index not in taken:
            pairs.append((one, index))
            taken.add(index)
    unclear = {
        index: questions
        for index, item in enumerate(there)
        if index not in taken
        and isinstance(item, Mapping)
        and (
            questions := {
                question
                for one in lacking
                if not kind or one.get(kind) == item.get(kind)
                for question in _may_lack(one, item)
            }
        )
    }
    return pairs, unclear


def _which(one: Mapping[str, Any], expected: Sequence[Mapping[str, Any]], there: Sequence[Any]) -> int | None:
    """Which of those there is the one that's expected. None unless it can be no other.

    Of what looks alike there have to be as many as the file has, and each that has its equipment still has to be
    there with it. A user can have removed one, added one, or put them in another order.
    """
    same = [other for other in expected if _alike(one, other)]
    those = [index for index, item in enumerate(there) if _alike(one, item)]
    if len(same) != len(those):
        return None

    def can_be(other: Mapping[str, Any]) -> list[int]:
        return [
            index
            for index in those
            if _alike(other, there[index])
            and _fits(other, there[index])
            and (len(same) == 1 or set(_named(other)) <= set(_named(there[index])))
        ]

    left = list(those)
    for other in same:
        if not any(_wanted(other)):
            index = next((index for index in can_be(other) if index in left), None)
            if index is None:
                return None
            left.remove(index)
    lacking = [other for other in same if any(_wanted(other))]
    candidates = [[index for index in can_be(other) if index in left] for other in lacking]
    place = next(index for index, other in enumerate(lacking) if other is one)
    if all(list(_wanted(other)) == list(_wanted(one)) for other in lacking) and all(
        found == left for found in candidates
    ):
        # Whichever is which, they get the same
        return left[place]
    mine = candidates[place]
    others = {index for number, found in enumerate(candidates) if number != place for index in found}
    return mine[0] if len(mine) == 1 and mine[0] not in others else None


def _is_item(value: Any) -> bool:
    """Whether it has fields of its own, and isn't a reference by itself."""
    return isinstance(value, Mapping) and referred(value) is None


def _alike(expected: Mapping[str, Any], other: Any) -> bool:
    """Whether what the file sets of it is the same, apart from what it names."""
    if not isinstance(other, Mapping):
        return False
    plain = {name: one for name, one in expected.items() if isinstance(one, str | int | float) or one is None}
    now = {name: one.value if isinstance(one, Given) else one for name, one in other.items()}
    return all(name in now and now[name] == one for name, one in plain.items())


def _fits(expected: Any, now: Any) -> bool:
    """Whether what it names is what's expected, and nothing where that was deleted. Lists aren't looked into."""
    if isinstance(expected, Wanted):
        return now in _EMPTY
    if _is_item(expected):
        return isinstance(now, Mapping) and all(_fits(one, now.get(name)) for name, one in expected.items())
    return not isinstance(expected, Mapping) or now == expected


def _inside(value: Any) -> Iterator[Any]:
    """Everything in a value that's a reference or stands for one, in its order."""
    if isinstance(value, Wanted) or (isinstance(value, Mapping) and referred(value) is not None):
        yield value
    elif isinstance(value, Mapping | list):
        for one in value.values() if isinstance(value, Mapping) else value:
            yield from _inside(one)


def _wanted(value: Any) -> Iterator[Wanted]:
    return (one for one in _inside(value) if isinstance(one, Wanted))


def _named(value: Any) -> Iterator[tuple[str, str] | None]:
    return (referred(one) for one in _inside(value) if not isinstance(one, Wanted))


def _may_lack(expected: Any, now: Any) -> set[str]:
    """The questions of what's empty in something, were it the one that's expected."""
    if isinstance(expected, Wanted):
        return {expected.question} if now in _EMPTY else set()
    if _is_item(expected):
        parts = expected.items() if isinstance(now, Mapping) else ()
        return {question for name, one in parts for question in _may_lack(one, now.get(name))}
    if not isinstance(expected, list):
        return set()
    if not any(_is_item(one) for one in expected):
        return {one.question for one in expected if isinstance(one, Wanted)}
    items = now if isinstance(now, list) else []
    return {question for one in expected for item in items for question in _may_lack(one, item)}


def fill(
    options: Mapping[str, Any], gaps: Sequence[Gap], chosen: Mapping[str, str], state: Mapping[str, str] | None
) -> dict[str, Any]:
    """The options with another piece of equipment where there's nothing.

    :param chosen: {"measurement": id} or {"channel": id}
    :param state: for a channel, the measurement that records what it's at
    """
    filled = copy.deepcopy(dict(options))
    for gap in gaps:
        value = chosen if not gap.wanted.state else state
        if value is None:
            continue
        if not gap.taken_out:
            option_tools.set_path(filled, gap.path, dict(value))
            continue
        path, _, index = gap.path.rpartition(".")
        listed = list(option_tools.get_path(filled, path) or [])
        if value not in listed:
            listed.insert(min(int(index), len(listed)), dict(value))
            option_tools.set_path(filled, path, listed)
    return filled
