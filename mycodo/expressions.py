"""Arithmetic a user types, such as ``x * 1.8 + 32``, worked out without running it as Python.

Used for a measurement's equation and for the conversions a user adds. An expression is parsed
once and only what's listed here is allowed: numbers, the named variables, + - * / // % **,
brackets, and a few functions. Anything else (names, attributes, calls to other things) is
refused when it's compiled, so nothing a user types can reach the system.
"""

import ast
import math
import operator
from collections.abc import Callable, Sequence

MAX_LENGTH = 500

def _power(base: float, exponent: float) -> float:
    result: float | complex = base**exponent
    if isinstance(result, complex):
        # Python answers a root of a negative number with a complex number
        raise ValueError("a negative number can't be raised to a fraction")
    return result


def _round(value: float, digits: float = 0.0) -> float:
    if digits != int(digits):
        raise ValueError("round's number of decimals is a whole number")
    return round(value, int(digits))


_BINARY: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: _power,
}
_UNARY: dict[type[ast.unaryop], Callable[[float], float]] = {ast.UAdd: operator.pos, ast.USub: operator.neg}
# Each function with the fewest and the most values it takes
_FUNCTIONS: dict[str, tuple[Callable[..., float], int, int]] = {
    "abs": (abs, 1, 1),
    "min": (min, 2, 20),
    "max": (max, 2, 20),
    "round": (_round, 1, 2),
    "sqrt": (math.sqrt, 1, 1),
    "exp": (math.exp, 1, 1),
    "log": (math.log, 1, 2),
    "log10": (math.log10, 1, 1),
    "sin": (math.sin, 1, 1),
    "cos": (math.cos, 1, 1),
    "tan": (math.tan, 1, 1),
    "floor": (math.floor, 1, 1),
    "ceil": (math.ceil, 1, 1),
}
_CONSTANTS = {"pi": math.pi, "e": math.e}


class ExpressionError(ValueError):
    """The expression can't be used, or can't be worked out for these values."""


class Expression:
    """A compiled expression. Call it with a value for each variable, in the order they were named."""

    def __init__(self, text: str, variables: Sequence[str] = ("x",)) -> None:
        if len(text) > MAX_LENGTH:
            raise ExpressionError(f"The expression is longer than {MAX_LENGTH} characters")
        self.text = text
        self.variables = tuple(variables)
        try:
            tree = ast.parse(text.strip(), mode="eval")
        except SyntaxError as error:
            raise ExpressionError(f"The expression isn't valid: {error.msg}") from None
        self._tree = tree.body
        self._check(self._tree)

    def __call__(self, *values: float) -> float:
        if len(values) != len(self.variables):
            raise ExpressionError(f"The expression needs {len(self.variables)} values, not {len(values)}")
        names = dict(zip(self.variables, (float(value) for value in values), strict=True))
        try:
            result = float(self._evaluate(self._tree, names))
        except (ArithmeticError, ValueError, TypeError) as error:
            raise ExpressionError(f"The expression can't be worked out: {error}") from None
        if math.isnan(result) or math.isinf(result):
            raise ExpressionError("The expression's result isn't a number")
        return result

    def _check(self, node: ast.expr) -> None:
        if isinstance(node, ast.Constant):
            # bool is an int in Python: True + 1 is not arithmetic a user means
            if isinstance(node.value, bool) or not isinstance(node.value, int | float):
                raise ExpressionError(f"Only numbers can be used, not {node.value!r}")
        elif isinstance(node, ast.Name):
            if node.id not in self.variables and node.id not in _CONSTANTS:
                raise ExpressionError(f"Unknown name: {node.id}")
        elif isinstance(node, ast.BinOp):
            if type(node.op) not in _BINARY:
                raise ExpressionError("Only + - * / // % ** can be used between values")
            self._check(node.left)
            self._check(node.right)
        elif isinstance(node, ast.UnaryOp):
            if type(node.op) not in _UNARY:
                raise ExpressionError("Only + and - can be used in front of a value")
            self._check(node.operand)
        elif isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCTIONS or node.keywords:
                raise ExpressionError(f"Only these functions can be used: {', '.join(sorted(_FUNCTIONS))}")
            _, fewest, most = _FUNCTIONS[node.func.id]
            if not fewest <= len(node.args) <= most:
                takes = str(fewest) if fewest == most else f"{fewest} to {most}"
                raise ExpressionError(f"{node.func.id} takes {takes} values, not {len(node.args)}")
            for argument in node.args:
                self._check(argument)
        else:
            raise ExpressionError("Only numbers, the variables, arithmetic and the listed functions can be used")

    def _evaluate(self, node: ast.expr, names: dict[str, float]) -> float:
        if isinstance(node, ast.Constant):
            # Always floats, so a power can overflow (an error) but never grow into a huge whole number
            return float(node.value)  # type: ignore[arg-type]
        if isinstance(node, ast.Name):
            return names[node.id] if node.id in names else _CONSTANTS[node.id]
        if isinstance(node, ast.BinOp):
            return _BINARY[type(node.op)](self._evaluate(node.left, names), self._evaluate(node.right, names))
        if isinstance(node, ast.UnaryOp):
            return _UNARY[type(node.op)](self._evaluate(node.operand, names))
        assert isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        function = _FUNCTIONS[node.func.id][0]
        return float(function(*(self._evaluate(argument, names) for argument in node.args)))

    def linear(self) -> tuple[float, float] | None:
        """The factor and offset when the expression is ``variable * factor + offset``, or None.

        Read from the expression itself, so it's exact and certain: only the variable, numbers,
        + and -, and multiplying or dividing by a number make a linear expression. Anything
        else that involves the variable (a power, rounding, a function) doesn't.
        """
        if len(self.variables) != 1:
            return None
        try:
            found = self._linear(self._tree)
        except (ArithmeticError, ValueError, TypeError):
            return None
        if found is None or not all(math.isfinite(number) for number in found):
            return None
        return found

    def _linear(self, node: ast.expr) -> tuple[float, float] | None:
        if isinstance(node, ast.Name) and node.id in self.variables:
            return 1.0, 0.0
        if isinstance(node, ast.Constant | ast.Name):
            return 0.0, self._evaluate(node, {})
        if isinstance(node, ast.UnaryOp):
            operand = self._linear(node.operand)
            if operand is None:
                return None
            sign = -1.0 if isinstance(node.op, ast.USub) else 1.0
            return sign * operand[0], sign * operand[1]
        if isinstance(node, ast.BinOp):
            left, right = self._linear(node.left), self._linear(node.right)
            if left is None or right is None:
                return None
            if isinstance(node.op, ast.Add):
                return left[0] + right[0], left[1] + right[1]
            if isinstance(node.op, ast.Sub):
                return left[0] - right[0], left[1] - right[1]
            if isinstance(node.op, ast.Mult) and right[0] == 0:
                return left[0] * right[1], left[1] * right[1]
            if isinstance(node.op, ast.Mult) and left[0] == 0:
                return right[0] * left[1], right[1] * left[1]
            if isinstance(node.op, ast.Div) and right[0] == 0:
                return left[0] / right[1], left[1] / right[1]
            if left[0] == 0 and right[0] == 0:
                # Only numbers: 2 ** 10
                return 0.0, _BINARY[type(node.op)](left[1], right[1])
            return None
        assert isinstance(node, ast.Call)
        arguments = [self._linear(argument) for argument in node.args]
        if any(argument is None or argument[0] != 0 for argument in arguments):
            return None
        # Only numbers: sqrt(2)
        return 0.0, self._evaluate(node, {})
