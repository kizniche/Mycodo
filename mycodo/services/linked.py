"""Which Output is one that switches others, and which ones it switches."""

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from mycodo.registry import LoadedModule

MODULE_ID = "linked_outputs"
# How it's told whether such an Output is on
ANY, ALL, FIRST = "any", "all", "first"


@dataclass(frozen=True)
class Link:
    """One of the channels that such an Output switches."""

    channel_id: str
    # Off when that one is switched on, and on when it's switched off
    invert: bool = False


def switches_others(module: LoadedModule | None) -> bool:
    return module is not None and module.source == "builtin" and (module.kind, module.id) == ("output", MODULE_ID)


def links(options: Mapping[str, Any]) -> list[Link]:
    """The channels in such an Output's saved options, in the user's order."""
    return list(_links(options.get("outputs") or ()))


def _links(items: Iterable[Any]) -> Iterator[Link]:
    for item in items:
        chosen = item.get("channel") if isinstance(item, Mapping) else None
        if isinstance(chosen, Mapping) and chosen.get("channel"):
            yield Link(str(chosen["channel"]), bool(item.get("invert")))
