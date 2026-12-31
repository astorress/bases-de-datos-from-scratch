"""Una tabla: su heap, sus índices y las restricciones que se pueden comprobar mirando una sola fila.

Las que miran otras tablas (REFERENCES) están en catalog.py, que es quien las conoce a todas.
"""

from dataclasses import dataclass, field
from typing import NamedTuple

from .btree import BPlusTree, DuplicateKey
from .errors import ConstraintError, SQLError
from .expressions import compile_expression, truth
from .heap import HeapFile
from .record import coerce, decode_row, encode_row


class Field(NamedTuple):
    """Una columna en el resultado de un operador: de qué tabla viene, cómo se llama y su tipo."""

    table: str | None
    name: str
    type: str | None = None


@dataclass
class Column:
    name: str
    type: str
    not_null: bool = False


@dataclass
class Index:
    name: str
    columns: tuple  # nombres
    positions: tuple  # posiciones de esas columnas en la fila
    tree: BPlusTree

    def key(self, row):
        return tuple([row[i] for i in self.positions])


@dataclass
class ForeignKey:
    columns: tuple
    parent: str
    parent_columns: tuple


@dataclass
class Table:
    name: str
    columns: list
    heap: HeapFile
    indexes: list = field(default_factory=list)
    primary_key: tuple = ()
    checks: list = field(default_factory=list)  # pares (texto, función que evalúa la condición en una fila)
    foreign_keys: list = field(default_factory=list)

    def __post_init__(self):
        self.types = [c.type for c in self.columns]
        self._positions = {c.name: i for i, c in enumerate(self.columns)}

    def position(self, column):
        if column not in self._positions:
            raise SQLError(f"la tabla {self.name} no tiene la columna {column}")
        return self._positions[column]

    def fields(self, alias=None):
        return [Field(alias or self.name, c.name, c.type) for c in self.columns]

    def add_check(self, expression):
        """Falla de una vez si la condición nombra algo que no existe, y no en el primer INSERT."""
        self.checks.append((str(expression), compile_expression(expression, self.fields())))

    def index_on(self, columns):
        """Un índice cuyas primeras columnas sean exactamente esas, o None."""
        return next((i for i in self.indexes if i.columns[: len(columns)] == tuple(columns)), None)

    # ── Leer ─────────────────────────────────────────────────────────────────────────────────────

    def scan(self):
        for rid, record in self.heap.scan():
            yield rid, decode_row(record, self.types)

    def fetch(self, rid):
        return decode_row(self.heap.read(rid), self.types)

    # ── Escribir ─────────────────────────────────────────────────────────────────────────────────

    def validate(self, values):
        """Dominios, NOT NULL y CHECK. Devuelve la fila lista para guardar."""
        row = []
        for column, value in zip(self.columns, values, strict=True):
            try:
                row.append(coerce(value, column.type))
            except SQLError as error:
                raise SQLError(f"{self.name}.{column.name}: {error}") from None
            if value is None and column.not_null:
                raise ConstraintError(f"{self.name}.{column.name} no acepta NULL")
        for text, holds in self.checks:
            # CHECK solo rechaza lo falso: con NULL la condición es desconocida y la fila pasa.
            if truth(holds(row)) is False:
                raise ConstraintError(f"{self.name}: la fila no cumple CHECK {text}")
        return tuple(row)

    def insert(self, row):
        rid = self.heap.insert(encode_row(row, self.types))
        self._index(row, rid)
        return rid

    def delete(self, rid, row):
        self._unindex(row, rid)
        self.heap.delete(rid)

    def update(self, changes):
        """Aplica [(rid, fila vieja, fila nueva)] como un solo cambio.

        Primero salen de los índices todas las claves viejas y después entran las nuevas. Por eso
        `SET id = id + 1` funciona: la unicidad se juzga con la sentencia terminada, no fila por fila.
        """
        for rid, old, _ in changes:
            self._unindex(old, rid)
        for rid, _, new in changes:
            self._index(new, self.heap.update(rid, encode_row(new, self.types)))

    def _index(self, row, rid):
        for index in self.indexes:
            try:
                index.tree.insert(index.key(row), rid)
            except DuplicateKey:
                key = ", ".join(f"{c}={v!r}" for c, v in zip(index.columns, index.key(row)))
                raise ConstraintError(f"{self.name}: ya existe una fila con {key} ({index.name})") from None

    def _unindex(self, row, rid):
        for index in self.indexes:
            index.tree.delete(index.key(row), rid)
