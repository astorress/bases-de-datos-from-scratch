"""Puntos de falla: sitios del código donde podemos «cortar la luz» a propósito.

Un protocolo de recuperación que solo se prueba cerrando bien el programa no está probado. Cada punto
marca un instante delicado; al armarlo, la ejecución muere justo ahí y el archivo queda como quedaría
en el disco. Después se abre la base otra vez y se mira qué sobrevivió.
"""

FAILPOINTS = {
    "commit.start": "antes de escribir nada en el log",
    "wal.torn_page": "a mitad de escribir la imagen de una página en el log",
    "wal.before_commit": "todas las páginas en el log, pero sin el registro COMMIT",
    "wal.torn_commit": "a mitad de escribir el registro COMMIT",
    "wal.before_fsync": "COMMIT escrito pero sin fsync: se pierde todo lo que no se había sincronizado",
    "wal.after_fsync": "log sincronizado; el archivo de datos todavía no se entera",
    "evict.torn_page": "a mitad de escribir una página confirmada que salió de la caché",
    "checkpoint.start": "antes de copiar páginas al archivo de datos",
    "checkpoint.torn_page": "a mitad de copiar una página al archivo de datos",
    "checkpoint.before_fsync": "páginas copiadas, archivo de datos sin sincronizar",
    "checkpoint.before_truncate": "archivo de datos sincronizado, log todavía lleno",
    "checkpoint.end": "log ya vacío",
    "recovery.torn_page": "a mitad de reescribir una página durante la recuperación",
    "recovery.before_truncate": "recuperación hecha, log todavía lleno",
}


class SimulatedCrash(BaseException):
    """El corte de luz. Hereda de BaseException para que ningún `except Exception` lo «arregle»."""


class FailPoints:
    def __init__(self):
        self._armed = {}

    def arm(self, name, hits=1):
        """Prepara el corte para la vez número `hits` que la ejecución pase por `name`."""
        if name not in FAILPOINTS:
            raise ValueError(f"no existe el punto de falla {name!r}; hay: {', '.join(FAILPOINTS)}")
        self._armed[name] = hits

    def hit(self, name, last_words=None):
        """Se llama al pasar por el punto. `last_words` es lo que alcanza a pasar antes de morir."""
        if name not in self._armed:
            return
        self._armed[name] -= 1
        if self._armed[name] == 0:
            del self._armed[name]
            if last_words:
                last_words()
            raise SimulatedCrash(f"{name}: {FAILPOINTS[name]}")
