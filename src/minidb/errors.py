"""Los errores que puede ver quien usa minidb. Todos heredan de MiniDBError."""

from contextlib import contextmanager


class MiniDBError(Exception):
    """Cualquier error de minidb."""


class SQLError(MiniDBError):
    """La sentencia está mal escrita, nombra algo que no existe o mezcla tipos incompatibles."""


class ConstraintError(MiniDBError):
    """La sentencia es válida, pero dejaría la base en un estado que el esquema prohíbe."""


class StorageError(MiniDBError):
    """Problema con el archivo, las páginas o el tamaño de lo que se quiere guardar."""


class DatabaseLocked(StorageError):
    """Otra conexión ya tiene abierta la base."""


@contextmanager
def limit_depth():
    """El árbol se recorre con funciones recursivas; si es demasiado hondo, que el error se entienda."""
    try:
        yield
    except RecursionError:
        raise SQLError("la sentencia tiene demasiadas condiciones encadenadas o paréntesis anidados") from None
