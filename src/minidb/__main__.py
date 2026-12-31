"""Consola SQL:  python -m minidb data/minidb/libreria

También lee de una tubería:  echo "SELECT 1 + 1;" | python -m minidb ruta
"""

import sys

from . import Database, MiniDBError
from .sql.lexer import is_complete

HELP = """Escribe SQL terminado en punto y coma; puede ocupar varias líneas.
  .tables        tablas y vistas, con su número de filas
  .schema [t]    los CREATE con que se hicieron
  .stats         páginas leídas y escritas desde que se abrió la base
  .checkpoint    pasa el log al archivo de datos
  .help          esta ayuda
  .quit          salir (también Ctrl-D)
Para ver un plan: EXPLAIN SELECT ...;  o, ejecutándolo, EXPLAIN ANALYZE SELECT ...;"""


def command(db, line):
    name, _, argument = line.partition(" ")
    argument = argument.strip()
    if name == ".tables":
        for table, kind in db.execute("SELECT table_name, kind FROM minidb_tables ORDER BY kind, table_name"):
            try:
                rows = db.execute(f'SELECT COUNT(*) FROM "{table}"').scalar()
            except MiniDBError:  # una vista cuya tabla ya no existe
                rows = "?"
            print(f"  {table:<24} {({'table': 'tabla', 'view': 'vista', 'system': 'catálogo'})[kind]:<9} {rows:>8} filas")
    elif name == ".schema":
        for source in ("minidb_tables", "minidb_indexes"):
            for table, sql in db.execute(f"SELECT table_name, sql FROM {source} WHERE sql IS NOT NULL"):
                if argument == table or not argument and not table.startswith("minidb_"):
                    print(sql + ";")
    elif name == ".stats":
        for label, value in vars(db.stats).items():
            print(f"  {label:<10} {value:>10}")
        print(f"  {'páginas':<10} {db.pager.page_count:>10}")
    elif name == ".checkpoint":
        db.checkpoint()
    else:
        print(HELP if name == ".help" else f"no conozco {name}; prueba .help")


def run(db, sql):
    """Ejecuta e imprime. Devuelve False si hubo error, para que la consola siga y la tubería se detenga."""
    try:
        for result in db.executescript(sql):
            print(result if result.columns else f"listo {result}")
        return True
    except MiniDBError as error:
        print(f"error: {error}", file=sys.stderr)
        return False


def main():
    if len(sys.argv) != 2:
        sys.exit("uso: python -m minidb RUTA_DE_LA_BASE")
    interactive = sys.stdin.isatty()
    if interactive:
        try:
            import readline  # noqa: F401  (con solo importarlo, input() gana historial y flechas)
        except ImportError:
            pass
    try:
        db = Database(sys.argv[1])
    except (MiniDBError, OSError) as error:
        sys.exit(f"error: {error}")
    with db:
        if interactive:
            print(f"minidb en {sys.argv[1]}. Escribe .help para ver la ayuda.")
        pending, ok = "", True
        while ok or interactive:
            try:
                line = input(("minidb> " if not pending else "   ...> ") if interactive else "")
            except EOFError:
                if pending.strip():
                    ok = run(db, pending)
                break
            except KeyboardInterrupt:
                print()
                pending = ""
                continue
            if not pending and line.strip().startswith("."):
                if line.strip() in (".quit", ".exit"):
                    break
                command(db, line.strip())
                continue
            pending += line + "\n"
            if is_complete(pending):
                ok, pending = run(db, pending), ""
    sys.exit(0 if ok or interactive else 1)


if __name__ == "__main__":
    main()
