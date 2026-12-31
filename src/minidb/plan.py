"""Los operadores del álgebra relacional como iteradores.

Cada operador produce filas de a una y se las pide a sus hijos de la misma forma (el modelo Volcano, de
Goetz Graefe). Así LIMIT 3 puede parar todo el árbol después de tres filas. Los que necesitan ver una
entrada completa antes de responder la guardan en memoria: Sort, Aggregate y el lado derecho de los joins,
de EXCEPT y de INTERSECT.
"""

from itertools import islice

from .errors import SQLError
from .expressions import Accumulator, compile_expression, truth
from .sql import nodes as n
from .table import Field


class Operator:
    fields = ()    # qué columnas entrega
    children = ()  # de dónde saca las filas
    produced = 0   # cuántas filas entregó; lo muestra EXPLAIN ANALYZE

    def rows(self):
        raise NotImplementedError

    def __iter__(self):
        self.produced = 0
        for row in self.rows():
            self.produced += 1
            yield row

    def describe(self):
        return type(self).__name__

    def explain(self, analyze=False, depth=0):
        """El árbol como texto, con el resultado arriba y las tablas abajo."""
        actual = f"  [filas: {self.produced}]" if analyze else ""
        lines = ["   " * depth + ("└─ " if depth else "") + self.describe() + actual]
        for child in self.children:
            lines += child.explain(analyze, depth + 1)
        return lines


def _names(expressions):
    return ", ".join(map(str, expressions))


class SingleRow(Operator):
    """La fuente de un SELECT sin FROM: una fila sin columnas."""

    def rows(self):
        yield ()


class SeqScan(Operator):
    """Recorre todas las páginas de la tabla."""

    def __init__(self, table, alias=None, with_rid=False):
        self.table, self.alias, self.with_rid = table, alias or table.name, with_rid
        self.fields = table.fields(self.alias) + [Field("", "rid")] * with_rid

    def rows(self):
        for rid, row in self.table.scan():
            yield (*row, rid) if self.with_rid else row

    def _target(self):
        return self.table.name + (f" AS {self.alias}" if self.alias != self.table.name else "")

    def describe(self):
        return f"SeqScan {self._target()}"


class IndexScan(SeqScan):
    """Baja por el índice y trae del heap solo las filas que caen en el rango."""

    def __init__(self, scan, index, bounds, condition):
        super().__init__(scan.table, scan.alias, scan.with_rid)
        self.index, self.bounds, self.condition = index, bounds, condition

    def rows(self):
        for rid in self.index.tree.rids(**self.bounds):
            row = self.table.fetch(rid)
            yield (*row, rid) if self.with_rid else row

    def describe(self):
        return f"IndexScan {self._target()} con {self.index.name}: {self.condition}"


class Filter(Operator):
    """Selección, σ."""

    def __init__(self, child, condition):
        self.children, self.fields, self.condition = (child,), child.fields, condition

    def rows(self):
        test = compile_expression(self.condition, self.fields)
        for row in self.children[0]:
            if truth(test(row)):  # ni FALSE ni NULL pasan
                yield row

    def describe(self):
        return f"Filter {self.condition}"


class Project(Operator):
    """Proyección, π, con expresiones y nombres nuevos."""

    def __init__(self, child, expressions, fields):
        self.children, self.expressions, self.fields = (child,), expressions, fields

    def rows(self):
        runs = [compile_expression(e, self.children[0].fields) for e in self.expressions]
        for row in self.children[0]:
            yield tuple([run(row) for run in runs])

    def describe(self):
        return f"Project {_names(self.expressions)}"


class Rename(Operator):
    """Renombramiento, ρ: a una vista o subconsulta le pone el alias con que se usa afuera."""

    def __init__(self, child, alias):
        self.children, self.alias = (child,), alias
        self.fields = [Field(alias, f.name, f.type) for f in child.fields]

    def rows(self):
        return iter(self.children[0])

    def describe(self):
        return f"Rename {self.alias}"


class NestedLoopJoin(Operator):
    """Por cada fila de la izquierda recorre todas las de la derecha. Sirve para cualquier condición."""

    def __init__(self, left, right, kind, condition=None):
        self.children, self.kind, self.condition = (left, right), kind, condition
        self.fields = [*left.fields, *right.fields]

    def candidates(self):
        """Prepara la derecha y devuelve una función: fila izquierda -> filas derechas por comparar."""
        right = list(self.children[1])
        return lambda row: right

    def rows(self):
        test = compile_expression(self.condition or n.Literal(True), self.fields)
        candidates, nothing = self.candidates(), (None,) * len(self.children[1].fields)
        for left in self.children[0]:
            matched = False
            for right in candidates(left):
                if truth(test(row := left + right)):
                    matched = True
                    yield row
            if self.kind == "LEFT" and not matched:
                yield left + nothing

    def describe(self):
        if self.kind == "INNER" and self.condition is None:
            return "CrossProduct"
        return f"NestedLoopJoin {self.kind} {self.condition or 'TRUE'}"


class HashJoin(NestedLoopJoin):
    """Mete la derecha en un diccionario por su clave y busca ahí cada fila de la izquierda.

    Solo sirve para igualdades, pero cambia n × m comparaciones por n + m pasos.
    """

    def __init__(self, left, right, kind, keys, condition=None):
        super().__init__(left, right, kind, condition)
        self.keys = keys  # pares (columna de la izquierda, columna de la derecha)

    def candidates(self):
        left, right = self.children
        left_key = self._key([a for a, _ in self.keys], left.fields)
        right_key = self._key([b for _, b in self.keys], right.fields)
        buckets = {}
        for row in right:
            if None not in (key := right_key(row)):  # NULL no es igual a nada, ni a otro NULL
                buckets.setdefault(key, []).append(row)
        return lambda row: buckets.get(left_key(row), ())

    @staticmethod
    def _key(expressions, fields):
        runs = [compile_expression(e, fields) for e in expressions]
        return lambda row: tuple([run(row) for run in runs])

    def describe(self):
        extra = f" y además {self.condition}" if self.condition else ""
        return f"HashJoin {self.kind} " + " AND ".join(f"{a} = {b}" for a, b in self.keys) + extra


class Aggregate(Operator):
    """Agrupa con un diccionario y resume cada grupo. Entrega primero las claves y luego los agregados."""

    def __init__(self, child, groups, calls):
        self.children, self.groups, self.calls = (child,), groups, calls
        self.fields = [group_field(g, child.fields) for g in groups] + [Field("", str(c)) for c in calls]

    def rows(self):
        fields, table = self.children[0].fields, {}
        keys = [compile_expression(g, fields) for g in self.groups]
        for call in self.calls:
            Accumulator(call)  # valida la llamada aunque no haya filas
        inputs = [compile_expression(n.Literal(1) if isinstance(c.args[0], n.Star) else c.args[0], fields)
                  for c in self.calls]
        if not keys:
            table[()] = [Accumulator(c) for c in self.calls]  # sin GROUP BY siempre hay un grupo, aun vacío
        for row in self.children[0]:
            key = tuple([k(row) for k in keys])
            if key not in table:
                table[key] = [Accumulator(c) for c in self.calls]
            for accumulator, value in zip(table[key], inputs):
                accumulator.add(value(row))
        for key, accumulators in table.items():
            yield key + tuple([a.result() for a in accumulators])

    def describe(self):
        return "Aggregate " + _names(self.calls) + (f" GROUP BY {_names(self.groups)}" if self.groups else "")


def group_field(expression, fields):
    """El nombre con que sale una clave de agrupación: el suyo si es columna, su texto si es un cálculo."""
    if isinstance(expression, n.Column):
        return Field(expression.table, expression.name, type_of(expression, fields))
    return Field("", str(expression))


def type_of(expression, fields):
    """El tipo, cuando se conoce sin ejecutar nada: solo para columnas directas."""
    if isinstance(expression, n.Column):
        return next((f.type for f in fields if (f.table, f.name) == (expression.table, expression.name)), None)
    return None


class Sort(Operator):
    """Ordena en memoria. NULL cuenta como el valor más alto, igual que en PostgreSQL."""

    def __init__(self, child, keys):
        self.children, self.fields, self.keys = (child,), child.fields, keys

    def rows(self):
        rows = list(self.children[0])
        # El orden de Python es estable: ordenar por la última clave primero deja mandando a la primera.
        for expression, descending in reversed(self.keys):
            run = compile_expression(expression, self.fields)
            try:
                rows.sort(key=lambda row: (True, 0) if (v := run(row)) is None else (False, v), reverse=descending)
            except TypeError:
                raise SQLError(f"no se puede ordenar por {expression}: mezcla valores de tipos distintos") from None
        return iter(rows)

    def describe(self):
        return "Sort " + ", ".join(f"{e}{' DESC' if descending else ''}" for e, descending in self.keys)


class Limit(Operator):
    def __init__(self, child, limit, offset):
        for value in (limit, offset):
            if value is not None and (type(value) is not int or value < 0):
                raise SQLError("LIMIT y OFFSET deben ser enteros no negativos")
        self.children, self.fields, self.limit, self.offset = (child,), child.fields, limit, offset or 0

    def rows(self):
        end = None if self.limit is None else self.offset + self.limit
        return islice(self.children[0], self.offset, end)

    def describe(self):
        return f"Limit {'ALL' if self.limit is None else self.limit}" + f" OFFSET {self.offset}" * bool(self.offset)


def _unique(rows):
    """Deja pasar cada fila la primera vez que aparece. Recuerda las que ya salieron, pero no espera al final."""
    seen = set()
    for row in rows:
        if row not in seen:
            seen.add(row)
            yield row


class Distinct(Operator):
    """Quita duplicados: lo que en el modelo relacional es automático y en SQL hay que pedir."""

    def __init__(self, child):
        self.children, self.fields = (child,), child.fields

    def rows(self):
        return _unique(self.children[0])


class SetOperator(Operator):
    """Unión, diferencia e intersección. Las dos entradas deben tener columnas compatibles."""

    def __init__(self, op, left, right):
        if len(left.fields) != len(right.fields):
            raise SQLError(f"{op}: los dos lados deben tener el mismo número de columnas")
        for a, b in zip(left.fields, right.fields):
            numeric = {a.type, b.type} <= {"INTEGER", "REAL"}
            if a.type and b.type and a.type != b.type and not numeric:
                raise SQLError(f"{op}: {a.name} es {a.type} y {b.name} es {b.type}")
        self.op, self.children, self.fields = op, (left, right), [Field(None, f.name, f.type) for f in left.fields]

    def rows(self):
        left, right = self.children
        if self.op.startswith("UNION"):
            both = (row for side in (left, right) for row in side)
            return both if self.op == "UNION ALL" else _unique(both)
        seen, keep = set(right), self.op == "INTERSECT"
        return (row for row in _unique(left) if (row in seen) == keep)

    def describe(self):
        return self.op.title()
