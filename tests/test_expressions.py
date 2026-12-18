"""Arithmetic a user types."""

import math

import pytest

from mycodo.expressions import MAX_LENGTH, Expression, ExpressionError


@pytest.mark.parametrize(
    ("text", "x", "result"),
    [
        ("x", 3, 3),
        ("x * 1.8 + 32", 100, 212),
        ("(x - 32) * 5 / 9", 212, 100),
        ("-x + 1", 4, -3),
        ("x ** 2", 3, 9),
        ("x // 2 + x % 2", 7, 4),
        ("2 * pi * x", 1, 2 * math.pi),
        ("sqrt(x) + abs(-x)", 16, 20),
        ("max(x, 10) - min(x, 10)", 4, 6),
        ("round(log10(x) + exp(0))", 1000, 4),
        ("  x*2  ", 2, 4),
        ("1e3 * x", 2, 2000),
    ],
)
def test_arithmetic(text, x, result):
    assert Expression(text)(x) == pytest.approx(result)


def test_other_variables():
    volume = Expression("length * width * height", variables=("length", "width", "height"))
    assert volume(2, 3, 4) == 24
    with pytest.raises(ExpressionError, match="needs 3 values"):
        volume(2, 3)
    with pytest.raises(ExpressionError, match="Unknown name: x"):
        Expression("x * 2", variables=("value",))


@pytest.mark.parametrize(
    "text",
    [
        "",
        "x +",
        "y * 2",
        "__import__('os').system('id')",
        "open('/etc/passwd')",
        "x.real",
        "x.__class__",
        "(lambda: 1)()",
        "[x for x in (1, 2)]",
        "x if x else 1",
        "x > 1",
        "x and 1",
        "'a' * 3",
        "True + x",
        "x; x",
        "x = 1",
        "abs(x, key=1)",
        "pow(x, 2)",
        "x @ x",
        "~x",
        "x << 2",
        "f'{x}'",
    ],
)
def test_anything_but_arithmetic_is_refused_before_it_runs(text):
    with pytest.raises(ExpressionError):
        Expression(text)


@pytest.mark.parametrize(
    ("text", "x"),
    [("1 / x", 0), ("log(x)", 0), ("sqrt(x)", -1), ("x ** 0.5", -8), ("10 ** x", 1000), ("x ** x ** x", 9)],
)
def test_a_result_that_isnt_a_number_is_an_error(text, x):
    with pytest.raises(ExpressionError):
        Expression(text)(x)


def test_big_powers_fail_fast_instead_of_filling_memory():
    with pytest.raises(ExpressionError):
        Expression("9 ** 9 ** 9 ** 9")(0)


def test_long_expressions_are_refused():
    Expression("x" + " + 1" * 100)
    with pytest.raises(ExpressionError, match="longer"):
        Expression("x" + " + 1" * MAX_LENGTH)
