"""Text that can be sent and shown.

A text in Python can hold half a character (a lone surrogate, such as ``"\\ud800"``). It can't be written
as UTF-8, so a page or an answer with one in it fails as a whole. Text that comes from a module, a file or
a request can have one, by mistake or on purpose.
"""

import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

# One email address, without the name of a person and what else a header could hold
_ADDRESS = re.compile(r"[^\s@,;<>()\[\]\"\\\x00-\x1f\x7f]+@[^\s@,;<>()\[\]\"\\\x00-\x1f\x7f]+")
ADDRESSES_MOST = 20


def is_address(text: str) -> bool:
    """Whether a text is an email address, and nothing else."""
    return len(text) <= 320 and _ADDRESS.fullmatch(text) is not None


def addresses(text: str | None) -> list[str]:
    """The email addresses in a text with one on each line, or with commas between them. Raises ValueError for
    what isn't one."""
    found = [one.strip() for one in re.split(r"[\n,;]", text or "") if one.strip()]
    for one in found:
        if not is_address(one):
            raise ValueError(f"{one[:80]} isn't an email address")
    if len(found) > ADDRESSES_MOST:
        raise ValueError(f"Not more than {ADDRESSES_MOST} addresses")
    return list(dict.fromkeys(found))


# What the line for a message begins with that wasn't sent, as nothing is set up for it
NOT_SENT = "Not sent:"


def named(texts: Sequence[str]) -> str:
    """Texts as they're said in a sentence: "Add the grain", "Stir" and "Rest"."""
    each = [f'"{text}"' for text in texts]
    return " and ".join([", ".join(each[:-1]), each[-1]] if len(each) > 1 else each)


def are_done(texts: Sequence[str]) -> str:
    """What's waited for, after "until": "Stir" is done, or "Stir" and "Rest" are done."""
    return f"{named(texts)} {'are' if len(texts) > 1 else 'is'} done"


def is_sound(text: str) -> bool:
    """Whether a text can be written as UTF-8."""
    if text.isascii():
        return True
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def sound(text: str) -> str:
    """The text with a question mark for each half of a character."""
    return text if is_sound(text) else text.encode("utf-8", "replace").decode("utf-8")


def all_sound(data: Any) -> bool:
    """Whether every text in data (dicts, lists and what's in them) can be written as UTF-8, names included."""
    waiting = [data]
    while waiting:
        value = waiting.pop()
        if isinstance(value, str):
            if not is_sound(value):
                return False
        elif isinstance(value, Mapping):
            waiting += [*value, *value.values()]
        elif isinstance(value, list | tuple):
            waiting += value
    return True


def tidy(value: float) -> str:
    """A number as it's read: four digits of it, and no zeros at the end."""
    if not value or not math.isfinite(value):
        return "0" if not value else str(value)
    digits = max(0, 3 - math.floor(math.log10(abs(value))))
    text = f"{value:.{digits}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def lasts(seconds: float) -> str:
    """A length of time in words: "91 days", "1 h 30 min"."""
    if not seconds < 1e12:
        return "more than 30,000 years"
    if seconds < 0:
        return f"-{lasts(-seconds)}"
    while True:
        parts = []
        left = seconds
        for size, one, many in ((86400.0, "day", "days"), (3600.0, "h", "h"), (60.0, "min", "min")):
            count = int(left // size)
            if count:
                parts.append(f"{count} {one if count == 1 else many}")
                left -= count * size
        if left > 1e-9 and tidy(left) == "60":
            # The seconds would be read as 60, which is the next minute: carry it
            seconds += 60 - left
            continue
        if left > 1e-9 or not parts:
            parts.append(f"{tidy(left)} s")
        return " ".join(parts[:3])


def json_bytes(content: Any) -> bytes:
    """An answer as JSON that can always be sent, whatever text is in it."""
    said = json.dumps(content, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return said.encode("utf-8", "replace")
