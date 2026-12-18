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
        ("round(x, 2)", 3.14159, 3.14),
        ("round(x * 1.8 + 32, 1)", 21.55, 70.8),
        ("round(x)", 2.6, 3),
        ("log(x, 2)", 8, 3),
        ("max(x, 1, 2, 3)", 0, 3),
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
        # The wrong number of values for a function
        "min(x)",
        "abs(x, 1)",
        "round(x, 1, 2)",
        "sqrt()",
        "log(x, 2, 3)",
    ],
)
def test_anything_but_arithmetic_is_refused_before_it_runs(text):
    with pytest.raises(ExpressionError):
        Expression(text)


@pytest.mark.parametrize(
    ("text", "x"),
    [
        ("1 / x", 0),
        ("log(x)", 0),
        ("sqrt(x)", -1),
        ("x ** 0.5", -8),
        ("abs(x ** 0.5)", -8),
        ("10 ** x", 1000),
        ("x ** x ** x", 9),
        ("round(x, 1.5)", 2),
    ],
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


@pytest.mark.parametrize(
    ("text", "factor", "offset"),
    [
        ("x", 1, 0),
        ("x * 1.8 + 32", 1.8, 32),
        ("(x - 32) * 5 / 9", 5 / 9, -160 / 9),
        ("-x", -1, 0),
        ("+x - -x", 2, 0),
        ("x / 4 + x / 4", 0.5, 0),
        ("2 * (x + 1) - x", 1, 2),
        ("x * 2 ** 3", 8, 0),
        ("x * sqrt(4) + pi", 2, math.pi),
        ("x * 24 / 1000", 0.024, 0),
        ("7", 0, 7),
    ],
)
def test_a_linear_expression_gives_its_factor_and_offset(text, factor, offset):
    assert Expression(text).linear() == pytest.approx((factor, offset), rel=1e-15)


def test_the_factor_is_the_one_that_was_typed():
    assert Expression("x * 1.8 + 32").linear() == (1.8, 32.0)


@pytest.mark.parametrize(
    "text",
    [
        # These equal x at whole numbers, and aren't linear
        "round(x)",
        "floor(x)",
        "ceil(x)",
        "x // 1",
        "max(x, -100)",
        "min(x, 1000)",
        "x * x",
        "x ** 2",
        "x ** 1",
        "1 / x",
        "x % 5",
        "abs(x)",
        "exp(x)",
        "x / 0",
        "x * (1 / 0)",
        "x + 10 ** 1000",
    ],
)
def test_anything_else_isnt_linear(text):
    assert Expression(text).linear() is None


def test_linear_is_about_one_variable():
    assert Expression("a + b", variables=("a", "b")).linear() is None
