"""minidb: una base de datos relacional pequeña, en disco, hecha a mano con la biblioteca estándar.

De abajo hacia arriba, y en ese orden se lee mejor:

    failpoints, wal, pager    páginas de 4 KB y transacciones que sobreviven a un corte
    record, heap, btree       filas en bytes, tablas en páginas, índices B+
    table, catalog            restricciones, y el catálogo guardado como tablas
    sql/                      texto -> tokens -> árbol sintáctico
    expressions, plan         evaluar expresiones y operadores del álgebra relacional
    planner, optimizer        árbol sintáctico -> plan ingenuo -> plan bueno
    database                  la puerta de entrada: Database(ruta).execute(sql)
"""

from .database import Database, Result
from .errors import ConstraintError, DatabaseLocked, MiniDBError, SQLError, StorageError
from .failpoints import FAILPOINTS, FailPoints, SimulatedCrash

__all__ = ["FAILPOINTS", "ConstraintError", "Database", "DatabaseLocked", "FailPoints", "MiniDBError",
           "Result", "SQLError", "SimulatedCrash", "StorageError"]
