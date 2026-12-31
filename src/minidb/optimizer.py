"""El optimizador: cambia el plan por otro equivalente que lee y compara menos.

Usa tres reglas, siempre las mismas, sin estimar costos ni mirar estadísticas:

1. Empujar selecciones: filtrar lo antes posible, σ(A ⋈ B) = σ(A) ⋈ B si la condición solo mira A.
2. Usar un índice cuando la condición fija sus primeras columnas o les pone un rango.
3. Hash join cuando la condición del join es una igualdad entre columnas de los dos lados.

El orden de los joins es el que se escribió. Un optimizador de verdad también lo elige, y además sabe
que un índice no conviene si la condición deja pasar media tabla; para eso necesita estadísticas.
"""

from functools import reduce

from . import plan as p
from .errors import SQLError
from .expressions import constant, resolve
from .record import coerce
from .sql import nodes as n

FLIPPED = {"=": "=", "<": ">", ">": "<", "<=": ">=", ">=": "<="}


def optimize(tree, conditions=()):
    """Reconstruye el árbol dejando cada condición pendiente tan abajo como se pueda."""
    conditions = list(conditions)
    match tree:
        case p.Filter():
            return optimize(tree.children[0], conditions + conjuncts(tree.condition))
        case p.NestedLoopJoin():
            return _join(tree, conditions)
        case p.SeqScan():
            return _access_path(tree, conditions)
        case p.Sort():
            return p.Sort(optimize(tree.children[0], conditions), tree.keys)
        case p.Rename(children=(p.Project() as project,)):
            # Atravesar una vista: la condición sobre sus columnas se reescribe sobre las de adentro.
            inside = [_translate(c, tree.fields, project.expressions) for c in conditions]
            child = optimize(project.children[0], inside)
            return p.Rename(p.Project(child, project.expressions, project.fields), tree.alias)
        case p.SingleRow():
            return _filter(tree, conditions)
    # Aquí la condición no puede bajar: filtrar antes de un LIMIT o de agrupar daría otro resultado.
    tree.children = tuple(optimize(child) for child in tree.children)
    return _filter(tree, conditions)


def conjuncts(condition):
    """a AND b AND c -> [a, b, c]. Cada parte se puede mover por su cuenta."""
    if isinstance(condition, n.Binary) and condition.op == "AND":
        return conjuncts(condition.left) + conjuncts(condition.right)
    return [] if condition is None else [condition]


def _together(conditions):
    return reduce(lambda a, b: n.Binary("AND", a, b), conditions) if conditions else None


def _filter(tree, conditions):
    return p.Filter(tree, _together(conditions)) if conditions else tree


def _translate(condition, fields, expressions):
    def change(node):
        return expressions[resolve(fields, node)] if isinstance(node, n.Column) else node
    return n.transform(condition, change)


def _covers(tree, condition):
    """¿Ese lado tiene todas las columnas que la condición menciona?"""
    available = {(f.table, f.name) for f in tree.fields}
    return all((c.table, c.name) in available for c in n.find(condition, n.Column))


def _take(conditions, belongs):
    """Separa en dos listas: las que cumplen y las demás."""
    return [c for c in conditions if belongs(c)], [c for c in conditions if not belongs(c)]


def _join(join, conditions):
    left, right = join.children
    on = conjuncts(join.condition)
    if join.kind == "LEFT":
        # El LEFT JOIN conserva toda la izquierda, así que hay que cuidar qué se mueve: lo del WHERE solo
        # puede bajar a la izquierda, y lo del ON solo a la derecha.
        for_left, above = _take(conditions, lambda c: _covers(left, c))
        for_right, on = _take(on, lambda c: _covers(right, c))
    else:
        for_left, on = _take(conditions + on, lambda c: _covers(left, c))
        for_right, on = _take(on, lambda c: _covers(right, c))
        above = []
    left, right = optimize(left, for_left), optimize(right, for_right)
    keys, rest = [], []
    for condition in on:
        pair = _equality(condition, left, right)
        (keys if pair else rest).append(pair or condition)
    if keys:
        return _filter(p.HashJoin(left, right, join.kind, keys, _together(rest)), above)
    return _filter(p.NestedLoopJoin(left, right, join.kind, _together(rest)), above)


def _equality(condition, left, right):
    """(columna izquierda, columna derecha) si la condición es una igualdad que se puede resolver con hash."""
    match condition:
        case n.Binary("=", n.Column() as a, n.Column() as b):
            if not _covers(left, a):
                a, b = b, a
            types = p.type_of(a, left.fields), p.type_of(b, right.fields)
            # Con tipos distintos el hash no encontraría parejas que «=» sí acepta (una fecha y su texto).
            if None not in types and (types[0] == types[1] or set(types) == {"INTEGER", "REAL"}):
                return a, b
    return None


def _access_path(scan, conditions):
    """Elige entre recorrer la tabla y usar un índice."""
    usable = [(c, *found) for c in conditions if (found := _comparison(c, scan))]
    best, best_score = None, (0, 0, 0)
    for index in scan.table.indexes:
        equal, used = [], []
        for column in index.columns:
            match = next(((c, v) for c, name, op, v in usable if name == column and op == "="), None)
            if not match:
                break
            used.append(match[0])
            equal.append(match[1])
        bounds, ranged = _bounds(tuple(equal), index.columns[len(equal):], usable)
        score = (index.tree.unique and len(equal) == len(index.columns), len(equal), len(ranged))
        if score > best_score:
            best, best_score = (index, bounds, used + ranged), score
    if not best:
        return _filter(scan, conditions)
    index, bounds, used = best
    rest = [c for c in conditions if not any(c is u for u in used)]
    return _filter(p.IndexScan(scan, index, bounds, _together(used)), rest)


def _comparison(condition, scan):
    """(columna, operador, valor) si la condición compara una columna con una constante de su tipo."""
    match condition:
        case n.Binary(op, n.Column() as column, value) if op in FLIPPED:
            pass
        case n.Binary(op, value, n.Column() as column) if op in FLIPPED:
            op = FLIPPED[op]
        case _:
            return None
    if n.find(value, n.Column):
        return None
    try:
        value = coerce(constant(value), p.type_of(column, scan.fields))
    except SQLError:  # por ejemplo price > 10.5 con price entero: lo resuelve el filtro, no el índice
        return None
    return None if value is None else (column.name, op, value)


def _bounds(equal, remaining, usable):
    """Los límites del recorrido: el prefijo fijo y, si se puede, un rango en la columna que sigue."""
    bounds, used = {"low": equal, "high": equal}, []
    if remaining:
        for side, inclusive, operators in (("low", "low_inclusive", (">", ">=")),
                                           ("high", "high_inclusive", ("<", "<="))):
            for condition, name, op, value in usable:
                if name == remaining[0] and op in operators:
                    bounds[side], bounds[inclusive] = (*equal, value), op.endswith("=")
                    used.append(condition)
                    break
        if used and bounds["low"] == equal:  # col < 5 no incluye los NULL, que en el índice van de primeros
            bounds["low"], bounds["low_inclusive"] = (*equal, None), False
    return bounds, used
