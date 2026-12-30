"""What the Inputs that read JSON share: a value that a JMESPATH expression finds in it, as a number."""

import functools
import json
import re
from typing import Any

from mycodo.module import ModuleError
from mycodo.module.declaration import Dependency

DEPENDENCIES: list[Dependency] = [{"pip": "jmespath", "version": ">=1.1", "imports": "jmespath"}]
# What's said in the help of each option that takes one
EXAMPLES = (
    "a name such as temperature, one inside another as air.temperature, an item of a list as sensors[0].temperature, "
    "or one that's searched for, as sensors[?id=='roof'].temperature | [0]. More is at jmespath.org"
)

# A name and nothing else, also with characters that an expression has in quotes: "soil-temp"
_NAME = re.compile(r"""[^][.|&*@(){}"'`<>=!?,]+""")


@functools.lru_cache(maxsize=512)
def _compiled(expression: str) -> Any:
    import jmespath

    return jmespath.compile(expression)


def check(expression: str | None, what: str) -> None:
    """Raises ModuleError for a text that isn't an expression.

    :param what: what's said of where it's from: "Value 2"
    """
    import jmespath

    text = (expression or "").strip()
    if not text or _NAME.fullmatch(text):
        return
    try:
        _compiled(text)
    except (jmespath.exceptions.JMESPathError, RecursionError) as error:
        why = str(error).splitlines()[0] if str(error) else type(error).__name__
        raise ModuleError(
            f"{what}: {text!r} isn't a JMESPATH expression: {why}. An item of a list is in brackets, as in "
            'sensors[0].temperature, and a name with a space, a dot or a dash in quotes, as in air."pm2.5"'
        ) from None


def at(found: Any, expression: str) -> Any:
    """What an expression finds in decoded JSON. A name at the top counts as it is, whatever is in it. Raises
    ValueError when there's nothing."""
    if isinstance(found, dict) and expression in found:
        return found[expression]
    if _NAME.fullmatch(expression):
        raise ValueError(f"The payload has nothing at {expression}")
    try:
        value = _compiled(expression).search(found)
    except RecursionError:
        raise ValueError(f"{expression} goes too deep") from None
    except (ValueError, ArithmeticError) as error:
        # jmespath's own are ValueErrors: a function that was given a text for a number. One such as ceil() can't
        # do anything with Infinity.
        raise ValueError(f"{expression}: {str(error).splitlines()[0] if str(error) else error!r}") from None
    if value is None:
        raise ValueError(f"The payload has nothing at {expression}")
    return value


def number(found: Any) -> float:
    """A value as a number: on, off, true and false are 1 and 0. Raises ValueError for one that isn't."""
    if isinstance(found, bool):
        return 1.0 if found else 0.0
    if isinstance(found, int | float):
        try:
            return float(found)
        except OverflowError:
            raise ValueError("Not a number that can be used: it has too many digits") from None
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
    raise ValueError(f"Not a number: {shown(found)}")


def shown(found: Any) -> str:
    """A value that isn't a number, for a message: a list or an object as JSON, and not too long."""
    if found is None:
        return "null"
    text = json.dumps(found) if isinstance(found, dict | list) else repr(str(found))
    return text if len(text) <= 80 else f"{text[:80]}..."
