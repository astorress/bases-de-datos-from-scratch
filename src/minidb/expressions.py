"""Evaluar expresiones: se traducen una vez a funciones de Python y luego se aplican a cada fila.

NULL significa «no se sabe», y por eso SQL usa tres valores de verdad: TRUE, FALSE y NULL (aquí None).
Casi cualquier operación con un desconocido da desconocido. Las excepciones son las que no necesitan el
dato: FALSE AND NULL es FALSE, porque da igual qué valor sea; TRUE OR NULL es TRUE por lo mismo.
"""

import operator
import re
from datetime import date
from functools import lru_cache

from .errors import SQLError
from .sql import nodes as n

COMPARISONS = {"=": operator.eq, "<>": operator.ne, "<": operator.lt, "<=": operator.le,
               ">": operator.gt, ">=": operator.ge}
AGGREGATES = ("COUNT", "SUM", "AVG", "MIN", "MAX")
NUMBER = (int, float)


def resolve(fields, column):
    """La posición de una columna entre las disponibles. Falla si no está o si hay dos candidatas."""
    found = [i for i, f in enumerate(fields)
             if f.name == column.name and (column.table is None or f.table == column.table)]
    if not found:
        raise SQLError(f"no existe la columna {column} en este punto de la consulta")
    if len(found) > 1:
        raise SQLError(f"la columna {column} es ambigua: antepón el nombre o alias de su tabla")
    return found[0]


def compile_expression(tree, fields):
    """Convierte una expresión en una función fila -> valor."""
    match tree:
        case n.Literal(value):
            return lambda row: value
        case n.Column():
            return operator.itemgetter(resolve(fields, tree))
        case n.Unary("NOT", operand):
            run = compile_expression(operand, fields)
            return lambda row: None if (v := truth(run(row))) is None else not v
        case n.Unary("-", operand):
            run = compile_expression(operand, fields)
            return lambda row: None if (v := run(row)) is None else arithmetic("-", 0, v)
        case n.IsNull(operand):
            run = compile_expression(operand, fields)
            return lambda row: run(row) is None
        case n.Binary("AND" | "OR" as op, left, right):
            return _logic(op == "OR", compile_expression(left, fields), compile_expression(right, fields))
        case n.Binary(op, left, right):
            return _strict(op, compile_expression(left, fields), compile_expression(right, fields))
        case n.InList(operand, items):  # a IN (x, y) es a = x OR a = y, y hereda sus NULL
            tests = [compile_expression(n.Binary("=", operand, item), fields) for item in items]
            return _any(tests)
        case n.Call(name, args, distinct):
            if name in AGGREGATES:
                raise SQLError(f"{name} no se puede usar aquí: resume varias filas, no una")
            if name not in FUNCTIONS or distinct:
                raise SQLError(f"no existe la función {name}")
            runs = [compile_expression(arg, fields) for arg in args]
            return lambda row: _call(name, [run(row) for run in runs])
        case n.Param():
            raise SQLError("aquí no se pueden usar parámetros")
    raise SQLError(f"{tree} no se puede usar aquí")


def constant(tree):
    """El valor de una expresión que no depende de ninguna fila."""
    if isinstance(tree, n.Literal):
        return tree.value
    return compile_expression(tree, [])(())


def truth(value):
    if value is None or value is True or value is False:
        return value
    raise SQLError(f"esperaba una condición y encontré el valor {value!r}")


def _logic(decisive, left, right):
    """AND y OR. `decisive` es el valor que resuelve por sí solo: FALSE para AND, TRUE para OR."""
    def run(row):
        a = truth(left(row))
        if a is decisive:
            return a
        b = truth(right(row))
        if b is decisive:
            return b
        return None if a is None or b is None else not decisive
    return run


def _any(tests):
    def run(row):
        results = [test(row) for test in tests]
        return True if True in results else None if None in results else False
    return run


def _strict(op, left, right):
    """Operadores que devuelven NULL si alguno de los lados es NULL."""
    compare = COMPARISONS.get(op)

    def run(row):
        a, b = left(row), right(row)
        if a is None or b is None:
            return None
        if compare:
            if type(a) is not type(b):
                a, b = align(a, b)
            return compare(a, b)
        if op == "LIKE":
            return like(a, b)
        if op == "||":
            return _text(a) + _text(b)
        return arithmetic(op, a, b)
    return run


def align(a, b):
    """Lleva dos valores de tipos distintos a uno comparable: número con número, y fecha con su texto."""
    if type(a) in NUMBER and type(b) in NUMBER:
        return a, b
    try:
        if type(a) is date and type(b) is str:
            return a, date.fromisoformat(b)
        if type(a) is str and type(b) is date:
            return date.fromisoformat(a), b
    except ValueError:
        pass
    raise SQLError(f"no se puede comparar {a!r} con {b!r}: son de tipos distintos")


def arithmetic(op, a, b):
    if type(a) not in NUMBER or type(b) not in NUMBER:
        raise SQLError(f"no se puede calcular {a!r} {op} {b!r}")
    try:
        return _calculate(op, a, b)
    except OverflowError:
        raise SQLError(f"el resultado de {op} no cabe en un REAL") from None


def _calculate(op, a, b):
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if b == 0:
        raise SQLError("división por cero")
    if type(a) is int and type(b) is int:  # entre enteros SQL trunca hacia cero; el // de Python, hacia abajo
        quotient = abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)
        return quotient if op == "/" else a - b * quotient
    if op == "%":
        raise SQLError("% solo funciona entre enteros")
    return a / b


def _text(value):
    return str(value).lower() if isinstance(value, bool) else str(value)


def like(text, pattern):
    if type(text) is not str or type(pattern) is not str:
        raise SQLError("LIKE solo funciona con textos")
    return _like_pattern(pattern).fullmatch(text) is not None


@lru_cache(maxsize=256)
def _like_pattern(pattern):
    """En LIKE, % es cualquier texto y _ es un solo carácter."""
    parts = {"%": ".*", "_": "."}
    return re.compile("".join(parts.get(c, re.escape(c)) for c in pattern), re.DOTALL)


FUNCTIONS = {"UPPER": str.upper, "LOWER": str.lower, "LENGTH": len, "ABS": abs,
             "ROUND": lambda value, digits=0: round(float(value), digits)}
FUNCTIONS["COALESCE"] = lambda *values: next((v for v in values if v is not None), None)


def _call(name, values):
    if name != "COALESCE" and None in values:
        return None
    try:
        return FUNCTIONS[name](*values)
    except (TypeError, ValueError, OverflowError):
        raise SQLError(f"{name} no acepta {', '.join(map(repr, values))}") from None


class Accumulator:
    """Resume los valores de un grupo de a uno en uno, sin guardarlos todos. Los agregados ignoran NULL."""

    def __init__(self, call):
        if len(call.args) != 1 or isinstance(call.args[0], n.Star) and call.name != "COUNT":
            raise SQLError(f"{call.name} recibe exactamente una expresión")
        self.name, self.count, self.value = call.name, 0, None
        self.seen = set() if call.distinct else None

    def add(self, value):
        if value is None or self.seen is not None and value in self.seen:
            return
        if self.seen is not None:
            self.seen.add(value)
        self.count += 1
        if self.name == "COUNT":
            return
        if self.name in ("SUM", "AVG"):
            self.value = arithmetic("+", self.value or 0, value)
        elif self.value is None:
            self.value = value
        else:
            new, best = align(value, self.value) if type(value) is not type(self.value) else (value, self.value)
            if new < best if self.name == "MIN" else new > best:
                self.value = value

    def result(self):
        if self.name == "COUNT":
            return self.count
        return self.value / self.count if self.name == "AVG" and self.count else self.value
