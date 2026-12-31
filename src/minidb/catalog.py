"""El catálogo: la base se describe a sí misma con tablas comunes y corrientes.

Es la regla 4 de Codd. Qué tablas hay, con qué columnas y restricciones, se guarda en cuatro tablas que
se consultan con el mismo SELECT que las demás. minidb no tiene otra copia: al abrir la base lee esas
filas y con ellas arma los objetos Table. Como viven en páginas, un CREATE TABLE también se puede deshacer
con ROLLBACK y también sobrevive a un corte.

Para poder leer el catálogo hay que saber dónde está antes de leerlo: sus páginas son siempre la 1 a la 4.
"""

from .btree import BPlusTree
from .errors import ConstraintError, SQLError
from .heap import HeapFile
from .sql.parser import parse
from .table import Column, ForeignKey, Index, Table

PREFIX = "minidb_"
SYSTEM_TABLES = """
CREATE TABLE minidb_tables (table_name TEXT NOT NULL, kind TEXT NOT NULL, first_page INTEGER, sql TEXT);
CREATE TABLE minidb_columns (table_name TEXT NOT NULL, position INTEGER NOT NULL, column_name TEXT NOT NULL,
                             type TEXT NOT NULL, not_null BOOLEAN NOT NULL);
CREATE TABLE minidb_constraints (table_name TEXT NOT NULL, kind TEXT NOT NULL, columns TEXT, check_sql TEXT,
                                 parent_table TEXT, parent_columns TEXT);
CREATE TABLE minidb_indexes (index_name TEXT NOT NULL, table_name TEXT NOT NULL, columns TEXT NOT NULL,
                             is_unique BOOLEAN NOT NULL, root_page INTEGER NOT NULL, sql TEXT);
"""


def _join(names):
    return ", ".join(names)


def _split(text):
    return tuple(text.split(", ")) if text else ()


class Catalog:
    def __init__(self, pager):
        self.pager = pager
        self.tables, self.views = {}, {}

    def bootstrap(self):
        """Crea el catálogo de una base nueva. Lo primero que registra es a sí mismo."""
        for _ in parse(SYSTEM_TABLES):
            HeapFile.create(self.pager)
        self._load_system()
        for statement, page in zip(parse(SYSTEM_TABLES), range(1, 5)):
            self._describe(statement, "system", page)

    def _load_system(self):
        self.tables, self.views = {}, {}
        for page, statement in enumerate(parse(SYSTEM_TABLES), start=1):
            columns = [Column(c.name, c.type, c.not_null) for c in statement.columns]
            self.tables[statement.name] = Table(statement.name, columns, HeapFile(self.pager, page))

    def load(self):
        """Reconstruye las tablas en memoria a partir de lo que dicen las filas del catálogo."""
        self._load_system()
        for name, kind, page, sql in self._rows("tables"):
            if kind == "view":
                self.views[name] = parse(sql)[0].query
            elif kind == "table":
                columns = sorted(row[1:] for row in self._rows("columns", name))
                self.tables[name] = Table(name, [Column(*c[1:]) for c in columns], HeapFile(self.pager, page))
        for name, owner, columns, unique, root, _ in self._rows("indexes"):
            self._attach_index(name, self.tables[owner], _split(columns), BPlusTree(self.pager, root, unique))
        for owner, kind, columns, check, parent, parent_columns in self._rows("constraints"):
            table = self.tables[owner]
            if kind == "PRIMARY KEY":
                table.primary_key = _split(columns)
            elif kind == "CHECK":
                table.add_check(parse(f"SELECT {check}")[0].body.items[0].expression)
            elif kind == "FOREIGN KEY":
                table.foreign_keys.append(ForeignKey(_split(columns), parent, _split(parent_columns)))

    def _rows(self, system_table, owner=None):
        table = self.tables[PREFIX + system_table]
        return [row for _, row in table.scan() if owner is None or row[0] == owner]

    def _add(self, system_table, *values):
        table = self.tables[PREFIX + system_table]
        table.insert(table.validate(values))

    def _remove(self, system_table, matches):
        table = self.tables[PREFIX + system_table]
        for rid, row in list(table.scan()):
            if matches(row):
                table.delete(rid, row)

    def table(self, name):
        if name not in self.tables:
            raise SQLError(f"no existe la tabla {name}" if name not in self.views else f"{name} es una vista")
        return self.tables[name]

    def writable(self, name):
        if name.startswith(PREFIX):
            raise SQLError(f"{name} es del catálogo: se cambia con CREATE y DROP, no a mano")
        return self.table(name)

    # ── CREATE ───────────────────────────────────────────────────────────────────────────────────

    def _check_new_name(self, name):
        if name in self.tables or name in self.views:
            raise SQLError(f"ya existe {name}")
        if name.startswith(PREFIX):
            raise SQLError(f"los nombres que empiezan por {PREFIX} están reservados para el catálogo")

    def _describe(self, statement, kind, page):
        self._add("tables", statement.name, kind, page, statement.sql)
        for position, column in enumerate(statement.columns, start=1):
            self._add("columns", statement.name, position, column.name, column.type, column.not_null)

    def create_table(self, statement):
        name, constraints = statement.name, statement.constraints
        self._check_new_name(name)
        names = [c.name for c in statement.columns]
        if len(set(names)) != len(names) or not names:
            raise SQLError(f"las columnas de {name} deben ser al menos una y no repetirse")
        keys = [c.columns for c in constraints if c.kind == "PRIMARY KEY"]
        if len(keys) > 1:
            raise SQLError(f"{name} tiene más de una PRIMARY KEY")
        # Integridad de entidad: ninguna columna de la clave primaria acepta NULL.
        columns = [Column(c.name, c.type, c.not_null or bool(keys) and c.name in keys[0]) for c in statement.columns]
        table = Table(name, columns, HeapFile.create(self.pager))
        self.tables[name] = table
        self._add("tables", name, "table", table.heap.first_page, statement.sql)
        for position, c in enumerate(columns, start=1):
            self._add("columns", name, position, c.name, c.type, c.not_null)
        # Primero las claves: una REFERENCES puede apuntar a esta misma tabla.
        for c in sorted(constraints, key=lambda c: c.kind not in ("PRIMARY KEY", "UNIQUE")):
            check = parent = None
            local, parent_columns = c.columns, ()
            if c.kind == "PRIMARY KEY":
                table.primary_key = local
                self._create_index(f"{name}_pkey", table, local, True)
            elif c.kind == "UNIQUE":
                self._create_index(f"{name}_{'_'.join(local)}_key", table, local, True)
            elif c.kind == "CHECK":
                table.add_check(c.check)
                check = str(c.check)
            else:
                key = self._foreign_key(table, c)
                table.foreign_keys.append(key)
                local, parent, parent_columns = key.columns, key.parent, key.parent_columns
            self._add("constraints", name, c.kind, _join(local) or None, check, parent, _join(parent_columns) or None)

    def _foreign_key(self, table, constraint):
        parent = self.writable(constraint.parent)
        referenced = constraint.parent_columns or parent.primary_key
        if not referenced or len(referenced) != len(constraint.columns):
            raise SQLError(f"REFERENCES {parent.name}: no coincide el número de columnas con la clave")
        index = next((i for i in parent.indexes if i.tree.unique and sorted(i.columns) == sorted(referenced)), None)
        if index is None:
            raise SQLError(f"{parent.name}({_join(referenced)}) no es PRIMARY KEY ni UNIQUE: no se puede referenciar")
        local = dict(zip(referenced, constraint.columns))
        key = ForeignKey(tuple(local[c] for c in index.columns), parent.name, index.columns)
        for mine, theirs in zip(key.columns, key.parent_columns):
            if table.types[table.position(mine)] != parent.types[parent.position(theirs)]:
                raise SQLError(f"{table.name}.{mine} y {parent.name}.{theirs} son de tipos distintos")
        return key

    def create_index(self, statement):
        self._create_index(statement.name, self.writable(statement.table), statement.columns,
                           statement.unique, statement.sql)

    def _create_index(self, name, table, columns, unique, sql=None):
        if any(i.name == name for t in self.tables.values() for i in t.indexes):
            raise SQLError(f"ya existe el índice {name}")
        if len(set(columns)) != len(columns):
            raise SQLError(f"el índice {name} repite columnas")
        index = self._attach_index(name, table, columns, BPlusTree.create(self.pager, unique))
        for rid, row in table.scan():
            index.tree.insert(index.key(row), rid)
        self._add("indexes", name, table.name, _join(columns), unique, index.tree.root, sql)

    @staticmethod
    def _attach_index(name, table, columns, tree):
        index = Index(name, tuple(columns), tuple(table.position(c) for c in columns), tree)
        table.indexes.append(index)
        return index

    def create_view(self, statement):
        """Una vista es solo su consulta guardada: no ocupa páginas ni se desactualiza."""
        self._check_new_name(statement.name)
        self._add("tables", statement.name, "view", None, statement.sql)
        self.views[statement.name] = statement.query

    # ── DROP ─────────────────────────────────────────────────────────────────────────────────────

    def drop(self, statement):
        name = statement.name
        if statement.kind == "INDEX":
            owner = next((t for t in self.tables.values() for i in t.indexes if i.name == name), None)
            exists = owner is not None
        else:
            exists = name in (self.tables if statement.kind == "TABLE" else self.views)
        if not exists:
            if statement.if_exists:
                return
            raise SQLError(f"no existe {name}")
        if statement.kind == "INDEX":
            self._drop_index(owner, name)
        elif statement.kind == "VIEW":
            self._remove("tables", lambda row: row[0] == name)
        else:
            self._drop_table(self.writable(name))
        self.load()

    def _drop_index(self, table, name):
        index = next(i for i in table.indexes if i.name == name)
        automatic = next(row[5] for row in self._rows("indexes") if row[0] == name) is None
        if automatic or any(key.parent == table.name and key.parent_columns == index.columns
                            for t in self.tables.values() for key in t.foreign_keys):
            raise ConstraintError(f"{name} sostiene una restricción de {table.name} y no se puede borrar")
        for page in index.tree.pages():
            self.pager.free(page)
        self._remove("indexes", lambda row: row[0] == name)

    def _drop_table(self, table):
        for child, _ in self.children(table):
            if child is not table:
                raise ConstraintError(f"{child.name} hace referencia a {table.name}: borra primero esa tabla")
        for page in [*table.heap.pages(), *(p for i in table.indexes for p in i.tree.pages())]:
            self.pager.free(page)
        for system_table in ("tables", "columns", "constraints"):
            self._remove(system_table, lambda row: row[0] == table.name)
        self._remove("indexes", lambda row: row[1] == table.name)

    # ── Integridad referencial ───────────────────────────────────────────────────────────────────

    def children(self, table):
        """Las tablas que apuntan a esta, con su clave foránea."""
        return [(t, key) for t in self.tables.values() for key in t.foreign_keys if key.parent == table.name]

    def check_references(self, table, removed=(), added=()):
        """Se llama al final de cada sentencia, cuando los cambios ya están puestos.

        Mirar al final permite que una sentencia pase por estados intermedios inválidos (borrar un jefe y
        su subalterno juntos, por ejemplo) mientras el resultado sea válido.
        """
        for key in table.foreign_keys:
            parent = self.tables[key.parent]
            for value in self._keys(table, key.columns, added):
                if not self._exists(parent, key.parent_columns, value):
                    raise ConstraintError(f"{table.name}({_join(key.columns)}) = {value}: "
                                          f"esa fila no existe en {parent.name}")
        for child, key in self.children(table):
            gone = {value for value in self._keys(table, key.parent_columns, removed)
                    if not self._exists(table, key.parent_columns, value)}
            if not gone:
                continue
            if child.index_on(key.columns):
                orphans = {value for value in gone if self._exists(child, key.columns, value)}
            else:  # sin índice en la hija toca recorrerla toda; al menos, una sola vez
                orphans = gone & self._keys(child, key.columns, (row for _, row in child.scan()))
            if orphans:
                raise ConstraintError(f"{child.name} todavía tiene filas que apuntan a "
                                      f"{table.name}({_join(key.parent_columns)}) = {min(orphans)}")

    @staticmethod
    def _keys(table, columns, rows):
        """Valores distintos de esas columnas. Una referencia con algún NULL no apunta a nadie."""
        positions = [table.position(c) for c in columns]
        keys = {tuple([row[i] for i in positions]) for row in rows}
        return {key for key in keys if None not in key}

    @staticmethod
    def _exists(table, columns, value):
        return next(table.index_on(columns).tree.rids(value, value), None) is not None
