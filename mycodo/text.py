"""Text that can be sent and shown.

A text in Python can hold half a character (a lone surrogate, such as ``"\\ud800"``). It can't be written
as UTF-8, so a page or an answer with one in it fails as a whole. Text that comes from a module, a file or
a request can have one, by mistake or on purpose.
"""

import json
from collections.abc import Mapping
from typing import Any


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


def json_bytes(content: Any) -> bytes:
    """An answer as JSON that can always be sent, whatever text is in it."""
    said = json.dumps(content, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return said.encode("utf-8", "replace")
