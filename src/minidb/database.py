"""La puerta de entrada: abre la base, ejecuta sentencias y decide qué pasa cuando algo falla."""

from contextlib import contextmanager
from dataclasses import dataclass, field, replace

from .catalog import Catalog
from .errors import MiniDBError, SQLError, StorageError, limit_depth
from .expressions import compile_expression, constant
from .failpoints import SimulatedCrash
from .optimizer import optimize
from .pager import Pager
from .plan import Filter, SeqScan
from .planner import Planner, qualify
from .sql import nodes as n
from .sql.parser import parse
from .wal import Stats


@dataclass
class Result:
    """Lo que devuelve una sentencia. `rowcount`: filas devueltas o cambiadas; `stats`: páginas usadas."""

    columns: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    rowcount: int = 0
    stats: Stats = field(default_factory=Stats)

    def __iter__(self):
        return iter(self.rows)

    def __len__(self):
        return len(self.rows)

    def scalar(self):
        """El único valor de un resultado de una fila y una columna."""
        return self.rows[0][0]

    def dicts(self):
        return [dict(zip(self.columns, row)) for row in self.rows]

    def __str__(self):
        count = f"({self.rowcount} fila{'s' * (self.rowcount != 1)})"
        if not self.columns:
            return count
        cells = [self.columns] + [["NULL" if v is None else str(v) for v in row] for row in self.rows]
        widths = [max(map(len, column)) for column in zip(*cells)]
        lines = [" | ".join(text.ljust(w) for text, w in zip(row, widths)).rstrip() for row in cells]
        return "\n".join([lines[0], "-+-".join("-" * w for w in widths), *lines[1:], count])


class Database:
    """Una base en un archivo. Mientras esté abierta, nadie más puede abrirla.

        with Database("data/minidb/libreria") as db:
            db.execute("SELECT title FROM books WHERE price < ?", [30000])

    Sin BEGIN, cada sentencia es su propia transacción. Con BEGIN, una sentencia que falla se deshace sola
    y la transacción sigue abierta: quien llama decide si confirma o no.
    """

    def __init__(self, path, cache_pages=256, checkpoint_pages=1000, failpoints=None):
        self.pager = Pager(path, cache_pages, checkpoint_pages, failpoints)
        self.failpoints = self.pager.failpoints
        self.catalog = Catalog(self.pager)
        self.planner = Planner(self.catalog)
        self.in_transaction = False
        self._closed = False
        with self._all_or_dead("abrir la base"):
            if self.pager.is_new:
                self.catalog.bootstrap()
                self.pager.commit()
            self.catalog.load()

    # ── Ejecutar ─────────────────────────────────────────────────────────────────────────────────

    def execute(self, sql, params=()):
        """Ejecuta una sentencia. Los ? se reemplazan por `params` como valores, nunca como texto."""
        return self._run(bind(self._one(sql), params))

    def executemany(self, sql, rows):
        """La misma sentencia con muchos juegos de parámetros, todo en una sola transacción."""
        statement, total = self._one(sql), 0
        if isinstance(statement, (n.Transaction, n.Query, n.Explain)):
            raise SQLError("executemany es para sentencias que cambian datos")
        bound = [bind(statement, params) for params in rows]
        if isinstance(statement, n.Insert) and statement.rows:  # muchos INSERT de una fila: uno de muchas
            bound = [replace(statement, rows=tuple(row for one in bound for row in one.rows))]
        before = self._snapshot()
        with self._statement():
            for one in bound:
                total += self._dispatch(one).rowcount
        return Result(rowcount=total, stats=self.pager.stats - before)

    def executescript(self, sql):
        """Varias sentencias separadas por `;`. Devuelve una lista con el resultado de cada una."""
        return [self._run(bind(statement, ())) for statement in parse(sql)]

    def plan(self, sql, params=(), optimized=True):
        """El árbol de operadores de un SELECT, sin ejecutarlo. Iterarlo produce las filas."""
        query = bind(self._one(sql), params)
        if not isinstance(query, n.Query):
            raise SQLError("solo se puede planear un SELECT")
        with self._guard():
            tree = self.planner.query(query)
            return optimize(tree) if optimized else tree

    @staticmethod
    def _one(sql):
        statements = parse(sql)
        if len(statements) != 1:
            raise SQLError(f"esperaba una sentencia y hay {len(statements)}; para varias usa executescript")
        return statements[0]

    def _run(self, statement):
        self._check_open()
        before = self._snapshot()
        if isinstance(statement, n.Transaction):
            self._transaction(statement.action)
            result = Result()
        elif isinstance(statement, (n.Query, n.Explain)):
            with self._guard():
                result = self._dispatch(statement)
        else:
            with self._statement():
                result = self._dispatch(statement)
        result.stats = self.pager.stats - before
        return result

    def _dispatch(self, statement):
        match statement:
            case n.Query():
                tree = optimize(self.planner.query(statement))
                rows = list(tree)
                return Result([f.name for f in tree.fields], rows, len(rows))
            case n.Explain(query, analyze):
                return self._explain(query, analyze)
            case n.Insert():
                return self._insert(statement)
            case n.Update():
                return self._update(statement)
            case n.Delete():
                return self._delete(statement)
            case n.CreateTable():
                self.catalog.create_table(statement)
            case n.CreateIndex():
                self.catalog.create_index(statement)
            case n.CreateView():
                self.planner.query(statement.query)  # si la consulta está mal, que falle aquí
                self.catalog.create_view(statement)
            case n.Drop():
                self.catalog.drop(statement)
        return Result()

    def _explain(self, query, analyze):
        tree, before = optimize(self.planner.query(query)), self._snapshot()
        if analyze:
            for _ in tree:
                pass
        lines = tree.explain(analyze)
        if analyze:
            used = self.pager.stats - before
            lines.append(f"páginas pedidas: {used.requested}, leídas del disco: {used.read}")
        return Result(["plan"], [(line,) for line in lines], len(lines))

    # ── Cambiar datos ────────────────────────────────────────────────────────────────────────────

    def _insert(self, statement):
        table = self.catalog.writable(statement.table)
        columns = statement.columns or [c.name for c in table.columns]
        positions = [table.position(c) for c in columns]
        if len(set(positions)) != len(positions):
            raise SQLError("INSERT repite una columna")
        if statement.query:
            source = list(optimize(self.planner.query(statement.query)))
        else:
            source = [[constant(e) for e in row] for row in statement.rows]
        added = []
        for values in source:
            if len(values) != len(positions):
                raise SQLError(f"hay {len(positions)} columnas y {len(values)} valores")
            row = [None] * len(table.columns)
            for position, value in zip(positions, values):
                row[position] = value
            added.append(table.validate(row))
        for row in added:
            table.insert(row)
        self.catalog.check_references(table, added=added)
        return Result(rowcount=len(added))

    def _targets(self, table, where):
        """Las filas que toca un UPDATE o DELETE, con su RID. Se buscan todas antes de cambiar la primera.

        Si se cambiaran sobre la marcha, una fila que se muda podría volver a aparecer más adelante en el
        recorrido y cambiarse dos veces (el «problema de Halloween»).
        """
        scan = SeqScan(table, with_rid=True)
        # El WHERE solo puede nombrar columnas de la tabla: el RID es un dato interno y SQL no lo ve.
        tree = scan if where is None else optimize(Filter(scan, qualify(where, table.fields())))
        return [(row[-1], row[:-1]) for row in tree]

    def _update(self, statement):
        table = self.catalog.writable(statement.table)
        sets = [(table.position(c), compile_expression(e, table.fields())) for c, e in statement.assignments]
        if len({position for position, _ in sets}) != len(sets):
            raise SQLError("UPDATE asigna dos veces la misma columna")
        changes = []
        for rid, old in self._targets(table, statement.where):
            new = list(old)
            for position, run in sets:
                new[position] = run(old)  # siempre con los valores viejos: SET a = b, b = a los intercambia
            changes.append((rid, old, table.validate(new)))
        table.update(changes)
        self.catalog.check_references(table, [old for _, old, _ in changes], [new for _, _, new in changes])
        return Result(rowcount=len(changes))

    def _delete(self, statement):
        table = self.catalog.writable(statement.table)
        targets = self._targets(table, statement.where)
        for rid, row in targets:
            table.delete(rid, row)
        self.catalog.check_references(table, removed=[row for _, row in targets])
        return Result(rowcount=len(targets))

    # ── Transacciones ────────────────────────────────────────────────────────────────────────────

    @contextmanager
    def transaction(self):
        """with db.transaction(): confirma al salir, o deshace todo si hubo un error."""
        self.execute("BEGIN")
        try:
            yield self
        except BaseException:
            if self.in_transaction and not self._closed:
                self.execute("ROLLBACK")
            raise
        if self.in_transaction:
            self.execute("COMMIT")

    def _transaction(self, action):
        if (action == "BEGIN") == self.in_transaction:
            raise SQLError("ya hay una transacción abierta" if self.in_transaction else "no hay transacción abierta")
        self.in_transaction = action == "BEGIN"
        if action == "COMMIT":
            self._commit()
        elif action == "ROLLBACK":
            with self._all_or_dead("ROLLBACK"):
                self.pager.rollback()
                self.catalog.load()

    @contextmanager
    def _statement(self):
        """Una sentencia que cambia datos: o se aplica completa, o no deja rastro."""
        self._check_open()
        with self._guard():
            try:
                yield
            except SimulatedCrash:
                raise
            except BaseException:
                with self._all_or_dead("deshacer la sentencia"):
                    self.pager.undo_statement()
                    self.catalog.load()  # lo que se sabía en memoria pudo quedar apuntando a páginas deshechas
                raise
        if self.in_transaction:
            self.pager.end_statement()
        else:
            self._commit()

    def _commit(self):
        with self._all_or_dead("COMMIT"):
            self.pager.commit()

    @contextmanager
    def _all_or_dead(self, action):
        """Para los pasos que no pueden quedar a medias: si algo los interrumpe, la conexión se da por muerta.

        No hay forma de saber cuánto alcanzó a llegar al disco, y repetir un fsync que falló no sirve: el
        sistema operativo puede contestar que sí aunque ya haya descartado los datos. Lo único seguro es
        parar y dejar que la recuperación, al abrir de nuevo, decida leyendo el log. Vale también para un
        Ctrl-C en mal momento.
        """
        try:
            yield
        except (OSError, StorageError) as error:
            self._abandon()
            raise StorageError(f"falló {action} ({error}); vuelve a abrir la base") from error
        except BaseException:
            self._abandon()
            raise

    @contextmanager
    def _guard(self):
        """Tras un corte simulado esta conexión queda muerta, como el proceso en un corte de verdad."""
        try:
            with limit_depth():
                yield
        except SimulatedCrash:
            self._abandon()
            raise
        except OSError as error:
            raise StorageError(f"falló el disco: {error}") from error

    # ── Mantenimiento ────────────────────────────────────────────────────────────────────────────

    @property
    def stats(self):
        """Contadores acumulados desde que se abrió la base."""
        return self._snapshot()

    def _snapshot(self):
        return Stats(**vars(self.pager.stats))

    def checkpoint(self):
        self._check_open()
        if self.in_transaction:
            raise MiniDBError("no se puede hacer checkpoint con una transacción abierta")
        with self._all_or_dead("el checkpoint"):
            self.pager.checkpoint()

    def _check_open(self):
        if self._closed:
            raise StorageError("la base está cerrada")

    def _abandon(self):
        self._closed = True
        self.pager.close()

    def close(self):
        """Cierra en orden. Una transacción sin COMMIT se deshace: nadie prometió guardarla."""
        if self._closed:
            return
        if self.in_transaction:
            self.execute("ROLLBACK")
        self.checkpoint()
        self._abandon()

    def __enter__(self):
        return self

    def __exit__(self, *exception):
        self.close()


def bind(statement, params):
    """Pone los parámetros en el árbol ya analizado. Por eso no hay inyección posible: el texto SQL no cambia."""
    params, used = tuple(params), set()
    if params and isinstance(statement, (n.CreateTable, n.CreateIndex, n.CreateView)):
        # El catálogo guarda el texto del CREATE, y en el texto el ? se quedaría sin su valor.
        raise SQLError("CREATE no acepta parámetros: escribe el valor en la sentencia")

    def change(node):
        if isinstance(node, n.Param):
            if node.index >= len(params):
                raise SQLError(f"faltan parámetros: llegaron {len(params)}")
            used.add(node.index)
            return n.Literal(params[node.index])
        return node
    with limit_depth():
        bound = n.transform(statement, change)
    if len(used) != len(params):
        raise SQLError(f"sobran parámetros: hay {len(used)} signos ? y llegaron {len(params)} valores")
    return bound
