"""The messages between the daemon and a module's process: JSON with its length first.

JSON and not pickle: what comes from a module's process is never run, whatever it says. Values JSON
doesn't have (a time, bytes, keys that aren't text) are written as an object whose one key begins with
``$``. An object of a module's own with such a key is written so that it comes back as it was.
"""

import base64
import binascii
import contextlib
import json
import math
import os
import socket
import struct
from collections.abc import Mapping, Set
from datetime import date, datetime, time, timedelta
from typing import Any, NoReturn

from mycodo.module import About, Answer, Change, ModuleError, Reading, SetupError
from mycodo.module.hardware import I2CError, NoAnswer, NoSuchPin, PinError, PinInUse, PwmNotSetUp, UartError
from mycodo.module.values import Values
from mycodo.text import sound

HEADER = struct.Struct(">I")
# Bytes of one message from a module's process, and to it: past values of a year can be a long list
MOST_FROM_A_MODULE = 1024 * 1024
MOST_TO_A_MODULE = 64 * 1024 * 1024
# Characters of what an error says, and of where it happened
SAID_MOST, TRACE_MOST = 4000, 20000

# What a module can tell apart, by name. Any other error of the daemon's arrives as a ModuleError.
_ERRORS: dict[str, type[Exception]] = {
    known.__name__: known
    for known in (
        ModuleError,
        SetupError,
        I2CError,
        NoAnswer,
        UartError,
        PinError,
        NoSuchPin,
        PinInUse,
        PwmNotSetUp,
        ValueError,
        TypeError,
        KeyError,
        LookupError,
    )
}


class WireError(Exception):
    """A message that makes no sense."""


class ModuleFault(Exception):
    """A mistake in a module's code: an error that isn't a ModuleError, in its process. It says the error's
    name with it, as the log and the page do."""

    def __init__(self, said: str, trace: str = "") -> None:
        super().__init__(said)
        self.trace = trace


def pack(message: Mapping[str, Any], most: int = MOST_FROM_A_MODULE) -> bytes:
    """A message as it's sent. Raises WireError for one that's too long or nested too deep."""
    try:
        body = json.dumps(_out(message), separators=(",", ":")).encode("utf-8", "surrogatepass")
    except (RecursionError, ValueError) as error:
        raise WireError(f"It can't be sent: {error}") from None
    if len(body) > most:
        raise WireError(f"It's too long: {len(body) / 1024:.0f} kB, and {most // 1024} kB is the most")
    return HEADER.pack(len(body)) + body


def length(header: bytes, most: int = MOST_FROM_A_MODULE) -> int:
    """The length of the message a header is for."""
    size: int = HEADER.unpack(header)[0]
    if size > most:
        raise WireError(f"A message of {size / 1024:.0f} kB, and {most // 1024} kB is the most")
    return size


def unpack(body: bytes) -> dict[str, Any]:
    """The message in what came after the header. Raises WireError for anything that isn't one."""
    try:
        message = _in(json.loads(body.decode("utf-8", "surrogatepass"), parse_constant=_not_a_number))
    except WireError:
        raise
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError, binascii.Error) as error:
        raise WireError(f"A message that can't be read: {type(error).__name__}: {error}") from None
    if not isinstance(message, dict):
        raise WireError(f"A message is an object, not {type(message).__name__}")
    return message


def _out(value: Any) -> Any:
    if value is None or isinstance(value, bool | str):
        # Of a class of its own (an enum, NumPy's): the text it is
        return str.__str__(value) if isinstance(value, str) else value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value) if math.isfinite(value) else {"$float": repr(float(value))}
    if isinstance(value, Mapping):
        if all(isinstance(key, str) and not key.startswith("$") for key in value):
            return {str.__str__(key): _out(one) for key, one in value.items()}
        return {"$map": [[_out(key), _out(one)] for key, one in value.items()]}
    if isinstance(value, bytes | bytearray | memoryview):
        return {"$bytes": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, datetime):
        return {"$time": value.isoformat()}
    if isinstance(value, date):
        return {"$date": value.isoformat()}
    if isinstance(value, time):
        return {"$clock": value.isoformat()}
    if isinstance(value, Values):
        return {"$values": [[name, _out(one)] for name, one in value]}
    if isinstance(value, timedelta):
        return {"$seconds": value.total_seconds()}
    if isinstance(value, Reading):
        return {"$reading": [value.value, value.time.isoformat(), value.age]}
    if isinstance(value, Change):
        return {"$change": [value.kind, value.id, value.value, value.time.isoformat()]}
    if isinstance(value, Answer):
        return {"$answer": [value.state, value.why, value.going_off]}
    if isinstance(value, About):
        about = [value.type, value.min_on, value.min_off, value.override, value.level, value.asked, value.reports]
        return {"$about": about}
    if isinstance(value, list | tuple | Set):
        return [_out(one) for one in value]
    if callable(getattr(type(value), "__float__", None)):
        # A library's own number (NumPy's, a Decimal): what it's stored as
        return _out(float(value))
    # Said as Python shows it, so whoever gets it can say what's wrong with it
    return repr(value)[:SAID_MOST]


def _not_a_number(name: str) -> NoReturn:
    raise WireError(f"{name} isn't a number in a message")


def _in(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        raise WireError("A number that's too large")
    if isinstance(value, list):
        return [_in(one) for one in value]
    if not isinstance(value, dict):
        return value
    if len(value) != 1 or not (key := next(iter(value))).startswith("$"):
        return {key: _in(one) for key, one in value.items()}
    given = value[key]
    if key == "$map":
        return {_in(name): _in(one) for name, one in given}
    if key == "$float":
        return {"nan": math.nan, "inf": math.inf, "-inf": -math.inf}[given]
    if key == "$bytes":
        return base64.b64decode(given, validate=True)
    if key == "$time":
        return datetime.fromisoformat(given)
    if key == "$date":
        return date.fromisoformat(given)
    if key == "$clock":
        return time.fromisoformat(given)
    if key == "$values":
        return Values({str(name): _in(one) for name, one in given})
    if key == "$seconds":
        return timedelta(seconds=given)
    if key == "$reading":
        number, at, age = given
        return Reading(float(number), datetime.fromisoformat(at), float(age))
    if key == "$change":
        kind, changed, now, at = given
        return Change(str(kind), str(changed), now, datetime.fromisoformat(at))
    if key == "$answer":
        state, why, going_off = given
        return Answer(str(state), str(why), bool(going_off))
    if key == "$about":
        kind, on, off, override, level, asked, reports = given
        return About(str(kind), float(on), float(off), str(override), bool(level), bool(asked), bool(reports))
    raise WireError(f"A value of a kind that isn't known: {key[:40]}")


def error_out(error: BaseException, trace: str = "") -> dict[str, Any]:
    """An error as it's sent. Whatever the error is: its own text can fail too."""
    known = next((cls.__name__ for cls in type(error).__mro__ if cls.__name__ in _ERRORS), "")
    try:
        text = "".join(str(error.args[0] if isinstance(error, KeyError) and error.args else error))[:SAID_MOST]
    except BaseException as failed:
        text = f"What it says can't be shown ({type(failed).__name__} in its own text)"
    sent: dict[str, Any] = {"as": known, "name": type(error).__name__, "text": text}
    if isinstance(error, PwmNotSetUp):
        sent["pin"], sent["line"] = error.pin, error.line
    if trace:
        sent["trace"] = trace[-TRACE_MOST:]
    return sent


def error_for_a_module(sent: Mapping[str, Any]) -> Exception:
    """What a module's question raises in its process: the daemon's error, as the same class."""
    cls, text = _ERRORS.get(str(sent.get("as", ""))), str(sent.get("text", ""))
    if cls is None:
        return ModuleError(f"{sent.get('name', 'Error')}: {text}")
    if cls is PwmNotSetUp:
        return PwmNotSetUp(str(sent.get("pin")), sent.get("line"))
    return cls(text)


def error_of_a_module(sent: Any) -> Exception:
    """What a call of a module raises in the daemon: its own words for the user, or the mistake in it."""
    if not isinstance(sent, Mapping):
        return WireError("An error that can't be read")
    # As long as they are when they're sent, whatever was, and without half characters: it's logged and shown
    cls, text = _ERRORS.get(str(sent.get("as", ""))), sound(str(sent.get("text", ""))[:SAID_MOST])
    if cls is not None and issubclass(cls, ModuleError):
        # Not the class itself: what tells them apart is the module's own business
        return ModuleError(text)
    name, trace = sound(str(sent.get("name", "Error"))[:100]), sound(str(sent.get("trace", ""))[-TRACE_MOST:])
    return ModuleFault(f"{name}: {text}", trace)


def keep_only(connection: socket.socket) -> None:
    """Close everything else that's open: a process that's a copy of another has all that one had, such as
    the connection the daemon gives its orders on. And nothing is read from or written to a terminal."""
    kept = connection.fileno()
    for name in os.listdir("/proc/self/fd"):
        if int(name) != kept:
            # The folder that was listed is among them, and closed already
            with contextlib.suppress(OSError):
                os.close(int(name))
    nothing = os.open(os.devnull, os.O_RDWR)
    for standard in (0, 1, 2):
        if standard not in (nothing, kept):
            os.dup2(nothing, standard)
