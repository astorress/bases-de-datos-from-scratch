"""Del árbol sintáctico a un plan ingenuo: el que sale de leer la consulta al pie de la letra.

Producto cartesiano de las tablas, después el filtro, después agrupar, ordenar y proyectar. Es correcto y
casi siempre carísimo; mejorarlo sin cambiar el resultado es trabajo de optimizer.py.
"""

from . import plan as p
from .errors import SQLError
from .expressions import AGGREGATES, constant, resolve
from .sql import nodes as n
from .table import Field


class Planner:
    def __init__(self, catalog):
        self.catalog = catalog

    def query(self, query):
        if isinstance(query.body, n.Select):
            tree = self.select(query.body, query.order_by)
        else:
            tree = self.set_operation(query.body)
            if query.order_by:
                items = [n.Item(n.Column(None, f.name), f.name) for f in tree.fields]
                keys = [(self._by_output(e, items) or e, down) for e, down in query.order_by]
                tree = p.Sort(tree, [(qualify(e, tree.fields), down) for e, down in keys])
        if query.limit is not None or query.offset is not None:
            limit, offset = (None if e is None else constant(e) for e in (query.limit, query.offset))
            tree = p.Limit(tree, limit, offset)
        return tree

    def set_operation(self, body):
        if isinstance(body, n.Select):
            return self.select(body)
        return p.SetOperator(body.op, self.set_operation(body.left), self.set_operation(body.right))

    def source(self, source):
        match source:
            case None:
                return p.SingleRow()
            case n.TableRef(name, alias):
                if name in self.catalog.views:  # una vista se reemplaza por su consulta
                    return p.Rename(self.query(self.catalog.views[name]), alias)
                return p.SeqScan(self.catalog.table(name), alias)
            case n.Derived(query, alias):
                return p.Rename(self.query(query), alias)
            case n.Join(kind, left, right, on):
                left, right = self.source(left), self.source(right)
                if repeated := {f.table for f in left.fields} & {f.table for f in right.fields}:
                    raise SQLError(f"{repeated.pop()} aparece dos veces en FROM: ponle un alias")
                fields = [*left.fields, *right.fields]
                return p.NestedLoopJoin(left, right, kind, None if on is None else qualify(on, fields))

    def select(self, select, order_by=()):
        tree = self.source(select.source)
        items = self._items(select.items, tree.fields)
        if select.where is not None:
            if aggregates(select.where):
                raise SQLError("WHERE mira filas sueltas; para filtrar por un agregado usa HAVING")
            tree = p.Filter(tree, qualify(select.where, tree.fields))

        order = [(self._by_output(e, items) or qualify(e, tree.fields), down) for e, down in order_by]
        having = None if select.having is None else qualify(select.having, tree.fields)
        groups = [self._group(e, items, tree.fields) for e in select.group_by]
        groups = list({str(g): g for g in groups}.values())  # GROUP BY a, a agrupa igual que GROUP BY a
        expressions = [item.expression for item in items]
        calls = {str(c): c for e in [*expressions, having, *(e for e, _ in order)] for c in aggregates(e)}
        if groups or calls or having is not None:
            tree = p.Aggregate(tree, groups, list(calls.values()))
            after = self._after_grouping(groups, calls, tree.fields)
            expressions = [after(e) for e in expressions]
            order = [(after(e), down) for e, down in order]
            if having is not None:
                tree = p.Filter(tree, after(having))

        if select.distinct and {str(e) for e, _ in order} - {str(e) for e in expressions}:
            raise SQLError("con DISTINCT solo se puede ordenar por lo que está en el SELECT")
        fields = [Field(None, item.alias, p.type_of(e, tree.fields)) for item, e in zip(items, expressions)]
        # Se ordena antes de proyectar porque ORDER BY puede usar columnas que no están en el SELECT.
        if order:
            tree = p.Sort(tree, order)
        tree = p.Project(tree, expressions, fields)
        return p.Distinct(tree) if select.distinct else tree

    def _items(self, items, fields):
        """Expande los * y le pone nombre a cada columna del resultado."""
        result = []
        for item in items:
            if isinstance(item.expression, n.Star):
                table = item.expression.table
                found = [f for f in fields if table is None or f.table == table]
                if not found:
                    raise SQLError(f"{table or ''}* no corresponde a ninguna tabla de FROM")
                result += [n.Item(n.Column(f.table, f.name), f.name) for f in found]
            else:
                written = item.expression
                name = item.alias or (written.name if isinstance(written, n.Column) else str(written))
                result.append(n.Item(qualify(written, fields), name))
        return result

    @staticmethod
    def _by_output(expression, items):
        """ORDER BY y GROUP BY aceptan la posición o el alias de una columna del SELECT."""
        if isinstance(expression, n.Literal) and type(expression.value) is int:
            if not 1 <= expression.value <= len(items):
                raise SQLError(f"el SELECT no tiene una columna número {expression.value}")
            return items[expression.value - 1].expression
        if isinstance(expression, n.Column) and expression.table is None:
            return next((item.expression for item in items if item.alias == expression.name), None)
        return None

    def _group(self, expression, items, fields):
        try:  # en GROUP BY la columna de la tabla le gana al alias, como manda el estándar
            found = qualify(expression, fields)
        except SQLError:
            found = None
        if found is None or isinstance(found, n.Literal):
            found = self._by_output(expression, items) or qualify(expression, fields)
        if aggregates(found):
            raise SQLError("no se puede agrupar por un agregado")
        return found

    @staticmethod
    def _after_grouping(groups, calls, fields):
        """Después de agrupar ya no hay filas originales: solo claves y agregados, que ahora son columnas."""
        computed = {str(g) for g in groups if not isinstance(g, n.Column)} | set(calls)

        def change(node):
            if str(node) in computed:
                return n.Column("", str(node))
            if isinstance(node, n.Column) and not any((f.table, f.name) == (node.table, node.name) for f in fields):
                raise SQLError(f"{node} debe estar en GROUP BY o dentro de un agregado")
            return node
        return lambda expression: n.transform(expression, change)


def aggregates(expression):
    return [c for c in n.find(expression, n.Call) if c.name in AGGREGATES]


def qualify(expression, fields):
    """Escribe cada columna con su tabla. De paso comprueba que exista y que no sea ambigua."""
    def change(node):
        if isinstance(node, n.Column):
            field = fields[resolve(fields, node)]
            return n.Column(field.table, field.name)
        return node
    return n.transform(expression, change)
