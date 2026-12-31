"""Las piezas del árbol sintáctico. Son inmutables: optimizar es construir otro árbol, no dañar este.

`str(expresión)` la devuelve como SQL; con eso se imprime EXPLAIN y se guarda cada CHECK en el catálogo.
"""

import re
from dataclasses import dataclass, is_dataclass

from .lexer import RESERVED

node = dataclass(frozen=True)


def quote(name):
    """Pone comillas dobles a un nombre solo si sin ellas se leería distinto."""
    plain = re.fullmatch(r"[^\W\d]\w*", name) and name == name.lower() and name.upper() not in RESERVED
    return name if plain else f'"{name}"'


# ── Expresiones ──────────────────────────────────────────────────────────────────────────────────


@node
class Literal:
    value: object

    def __str__(self):
        if self.value is None:
            return "NULL"
        if isinstance(self.value, bool):
            return str(self.value).upper()
        if isinstance(self.value, (int, float)):
            return repr(self.value)
        text = str(self.value).replace("'", "''")
        return f"'{text}'" if isinstance(self.value, str) else f"DATE '{text}'"


@node
class Param:
    index: int

    def __str__(self):
        return "?"


@node
class Column:
    table: str | None  # None si no se escribió; "" si es el resultado de un cálculo, no una columna real
    name: str

    def __str__(self):
        if self.table == "":
            return self.name
        return ".".join(quote(part) for part in (self.table, self.name) if part)


@node
class Star:
    table: str | None = None

    def __str__(self):
        return "*"


@node
class Unary:
    op: str  # NOT o -
    operand: object

    def __str__(self):
        return f"(NOT {self.operand})" if self.op == "NOT" else f"(-{self.operand})"


@node
class Binary:
    op: str
    left: object
    right: object

    def __str__(self):
        return f"({self.left} {self.op} {self.right})"


@node
class IsNull:
    operand: object

    def __str__(self):
        return f"({self.operand} IS NULL)"


@node
class InList:
    operand: object
    items: tuple

    def __str__(self):
        return f"({self.operand} IN ({', '.join(map(str, self.items))}))"


@node
class Call:
    name: str
    args: tuple
    distinct: bool = False

    def __str__(self):
        return f"{self.name}({'DISTINCT ' if self.distinct else ''}{', '.join(map(str, self.args))})"


# ── Consultas ────────────────────────────────────────────────────────────────────────────────────


@node
class Item:
    expression: object
    alias: str | None


@node
class TableRef:
    name: str
    alias: str


@node
class Derived:  # FROM (SELECT ...) alias
    query: object
    alias: str


@node
class Join:
    kind: str  # INNER o LEFT
    left: object
    right: object
    on: object | None


@node
class Select:
    items: tuple
    distinct: bool
    source: object | None
    where: object | None
    group_by: tuple
    having: object | None


@node
class SetOperation:
    op: str  # UNION, UNION ALL, EXCEPT o INTERSECT
    left: object
    right: object


@node
class Query:  # un Select o SetOperation con lo que se aplica al final
    body: object
    order_by: tuple = ()  # de pares (expresión, descendente)
    limit: object | None = None
    offset: object | None = None


# ── Sentencias ───────────────────────────────────────────────────────────────────────────────────


@node
class ColumnDef:
    name: str
    type: str
    not_null: bool


@node
class Constraint:
    kind: str  # PRIMARY KEY, UNIQUE, CHECK o FOREIGN KEY
    columns: tuple = ()
    check: object | None = None
    parent: str | None = None
    parent_columns: tuple = ()


@node
class CreateTable:
    name: str
    columns: tuple
    constraints: tuple
    sql: str


@node
class CreateIndex:
    name: str
    table: str
    columns: tuple
    unique: bool
    sql: str


@node
class CreateView:
    name: str
    query: Query
    sql: str


@node
class Drop:
    kind: str  # TABLE, INDEX o VIEW
    name: str
    if_exists: bool


@node
class Insert:
    table: str
    columns: tuple
    rows: tuple
    query: Query | None


@node
class Update:
    table: str
    assignments: tuple  # de pares (columna, expresión)
    where: object | None


@node
class Delete:
    table: str
    where: object | None


@node
class Transaction:
    action: str  # BEGIN, COMMIT o ROLLBACK


@node
class Explain:
    query: Query
    analyze: bool


# ── Recorrer y transformar ───────────────────────────────────────────────────────────────────────


def transform(tree, change):
    """Copia el árbol aplicando `change` a cada nodo, de arriba hacia abajo.

    Si `change` devuelve otro nodo, ese queda y no se mira adentro; si devuelve el mismo, se sigue bajando.
    """
    if isinstance(tree, tuple):
        parts = [transform(part, change) for part in tree]
        return tuple(parts) if any(a is not b for a, b in zip(parts, tree)) else tree
    if not is_dataclass(tree):
        return tree
    changed = change(tree)
    if changed is not tree:
        return changed
    parts = vars(tree)
    new = {name: part for name, old in parts.items() if (part := transform(old, change)) is not old}
    return type(tree)(**(parts | new)) if new else tree


def find(tree, kind):
    """Todos los nodos de una clase dentro del árbol."""
    found = []

    def visit(part):
        if isinstance(part, kind):
            found.append(part)
        return part
    transform(tree, visit)
    return found
