"""The messages between the daemon and a module's process."""

import math
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import pytest

from mycodo.isolation import wire
from mycodo.module import About, Answer, Change, ModuleError, Reading, SetupError
from mycodo.module.hardware import NoAnswer, PwmNotSetUp
from mycodo.module.values import Values

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)


def there(message, most=wire.MOST_FROM_A_MODULE):
    """A message as it arrives."""
    packed = wire.pack(message, most)
    header, body = packed[: wire.HEADER.size], packed[wire.HEADER.size :]
    assert wire.length(header, most) == len(body)
    return wire.unpack(body)


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        3,
        2.5,
        "text \u00b0C \ud800",
        [1, [2, "three"]],
        {"a": {"b": [1]}},
        {0: 21.5, 1: None},
        {"$time": "a module's own key"},
        {"$map": [[1, 2]]},
        {},
        b"\x00\xff",
        NOW,
        timedelta(seconds=90),
        date(2026, 12, 25),
        time(6, 30),
        Values({"i2c": Values({"bus": 1}), "$odd": [Values({})]}),
        Reading(21.5, NOW, 3.0),
        Change("channel", "abc", "on", NOW),
        Answer("waiting", "why", going_off=True),
        About("pwm", 5.0, 6.0, "kyle", level=True, asked=True),
    ],
)
def test_a_value_arrives_as_it_was(value):
    assert there({"value": value}) == {"value": value}


def test_what_json_doesnt_have_is_a_number_or_said():
    class Odd:
        def __repr__(self):
            return "<an odd one>"

    sent = there({"decimal": Decimal("1.5"), "tuple": (1, 2), "odd": Odd(), "bytes": bytearray(b"a")})
    assert sent == {"decimal": 1.5, "tuple": [1, 2], "odd": "<an odd one>", "bytes": b"a"}


def test_a_modules_own_nan_arrives_as_that():
    sent = there({"values": {0: math.nan, 1: math.inf, 2: -math.inf, 3: Decimal("NaN")}})["values"]
    assert math.isnan(sent[0]) and (sent[1], sent[2]) == (math.inf, -math.inf) and math.isnan(sent[3])


def test_one_that_is_too_long_isnt_sent_or_read():
    with pytest.raises(wire.WireError, match="too long"):
        wire.pack({"value": "x" * 200}, most=100)
    with pytest.raises(wire.WireError, match="is the most"):
        wire.length(wire.HEADER.pack(2**31))


def test_one_that_is_nested_too_deep_isnt_sent():
    deep: list = []
    for _ in range(100_000):
        deep = [deep]
    with pytest.raises(wire.WireError):
        wire.pack({"value": deep})


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"{",
        b"[1]",
        b"3",
        b"\xff\xfe",
        b"[" * 200_000,
        b'{"value":{"$time":"yesterday"}}',
        b'{"value":{"$time":3}}',
        b'{"value":{"$bytes":"?"}}',
        b'{"value":{"$map":[1]}}',
        b'{"value":{"$map":[[[1],2]]}}',
        b'{"value":{"$reading":[1]}}',
        b'{"value":{"$seconds":1e300}}',
        b'{"value":{"$unheard_of":1}}',
        b'{"value":NaN}',
        b'{"value":[-Infinity]}',
        b'{"value":1e999}',
        b'{"value":{"$float":"nothing"}}',
    ],
)
def test_what_makes_no_sense_is_refused_as_that(body):
    with pytest.raises(wire.WireError):
        wire.unpack(body)


def test_a_module_can_tell_the_daemons_errors_apart():
    assert type(wire.error_for_a_module(wire.error_out(NoAnswer("Nothing at 0x40")))) is NoAnswer
    assert str(wire.error_for_a_module(wire.error_out(KeyError("points")))) == "'points'"
    pwm = wire.error_for_a_module(wire.error_out(PwmNotSetUp("GPIO18", "dtoverlay=pwm")))
    assert (pwm.pin, pwm.line, str(pwm)) == ("GPIO18", "dtoverlay=pwm", str(PwmNotSetUp("GPIO18", "dtoverlay=pwm")))
    other = wire.error_for_a_module(wire.error_out(OSError("gone")))
    assert type(other) is ModuleError and str(other) == "OSError: gone"


def test_the_daemon_tells_a_modules_words_from_a_mistake_in_it():
    said = wire.error_of_a_module(wire.error_out(SetupError("No sensor")))
    assert isinstance(said, ModuleError) and str(said) == "No sensor"
    mistake = wire.error_of_a_module(wire.error_out(ZeroDivisionError("division by zero"), "Traceback"))
    assert isinstance(mistake, wire.ModuleFault) and not isinstance(mistake, ModuleError)
    assert (str(mistake), mistake.trace) == ("ZeroDivisionError: division by zero", "Traceback")
    assert isinstance(wire.error_of_a_module("nonsense"), wire.WireError)
