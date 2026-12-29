"""What the Inputs that read JSON share: a value at a place in it, as a number."""

from typing import Any


def path_of(text: str | None) -> list[str]:
    """The keys in a place as a user writes it: "sensors.0.temperature"."""
    return [part for part in (text or "").strip().split(".") if part]


def at(found: Any, path: list[str]) -> Any:
    """What's at a place in decoded JSON. Raises ValueError saying where it ends."""
    for depth, key in enumerate(path):
        where = ".".join(path[: depth + 1])
        if isinstance(found, dict) and key in found:
            found = found[key]
        elif isinstance(found, list) and key.isdigit() and int(key) < len(found):
            found = found[int(key)]
        else:
            raise ValueError(f"The payload has nothing at {where}")
    return found


def number(found: Any) -> float:
    """A value as a number: on, off, true and false are 1 and 0. Raises ValueError for one that isn't."""
    if isinstance(found, bool):
        return 1.0 if found else 0.0
    if isinstance(found, int | float):
        return float(found)
    if isinstance(found, str):
        word = found.strip().lower()
        if word in ("on", "true", "open", "yes"):
            return 1.0
        if word in ("off", "false", "closed", "no"):
            return 0.0
        try:
            return float(word)
        except ValueError:
            pass
    raise ValueError(f"Not a number: {str(found)[:80]!r}")
