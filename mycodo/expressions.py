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

_BINARY: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY: dict[type[ast.unaryop], Callable[[float], float]] = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCTIONS: dict[str, Callable[..., float]] = {
    "abs": abs,
    "min": min,
    "max": max,
    "round": round,
    "sqrt": math.sqrt,
    "exp": math.exp,
    "log": math.log,
    "log10": math.log10,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "floor": math.floor,
    "ceil": math.ceil,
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
        return float(_FUNCTIONS[node.func.id](*(self._evaluate(argument, names) for argument in node.args)))
