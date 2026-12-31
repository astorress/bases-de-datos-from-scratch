"""El pager: ve el archivo como un arreglo de páginas de 4 KB y administra cuáles están en memoria.

El disco se lee y se escribe por bloques, no por filas; por eso todo lo demás (tablas, índices, catálogo)
se guarda en páginas, y el costo de una consulta se mide en páginas.

Las páginas en memoria están en uno de dos grupos:

    _cache    limpias o ya confirmadas en el log. Se pueden sacar cuando falte espacio.
    _active   tocadas por la transacción abierta. No salen de memoria hasta confirmar (no-steal).

De cada página activa se guarda cómo estaba antes, en dos niveles: antes de la sentencia y antes de la
transacción. Deshacer es volver a poner esa copia, sin tocar el disco.

La página 0 es la cabecera: firma, cantidad de páginas y comienzo de la lista de páginas libres.
"""

import fcntl
import os
import struct
from collections import OrderedDict
from pathlib import Path

from .errors import DatabaseLocked, StorageError
from .failpoints import FailPoints
from .wal import WAL, Stats, write_at

PAGE_SIZE = 4096
MAGIC = b"minidb01"
HEADER = struct.Struct(">8sII")  # firma, cantidad de páginas, primera página libre
NEXT_FREE = struct.Struct(">I")


class Pager:
    def __init__(self, path, capacity=256, checkpoint_pages=1000, failpoints=None):
        self.path = Path(path)
        self.capacity, self.checkpoint_pages = capacity, checkpoint_pages
        self.failpoints = failpoints or FailPoints()
        self.stats = Stats()
        self._cache = OrderedDict()   # número -> bytearray, de la menos usada a la más reciente
        self._active = {}             # número -> bytearray
        self._before_statement = {}   # número -> bytes; None si la página no existía
        self._before_transaction = {}
        self._unsaved = set()         # confirmadas en el log que aún no están en el archivo de datos
        self.wal = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            self._lock()
            self.wal = WAL(f"{self.path}.wal", self.failpoints, self.stats)
            self._sync_directory()
            self.recovered_pages = self._recover()
            self.is_new = os.fstat(self._fd).st_size == 0
            if self.is_new:
                self._before_statement[0] = None
                self._active[0] = bytearray(PAGE_SIZE)
                HEADER.pack_into(self._active[0], 0, MAGIC, 1, 0)
            elif not self.read(0).startswith(MAGIC):
                raise StorageError(f"{self.path} no es una base de minidb")
        except BaseException:
            self.close()
            raise

    def _lock(self):
        # El candado es del sistema operativo: si el proceso muere, se suelta solo.
        try:
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise DatabaseLocked(f"{self.path} ya está abierta en otra conexión") from None

    def _sync_directory(self):
        # Un archivo recién creado también es un cambio en el directorio: sin esto podría desaparecer.
        directory = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    # ── Leer y modificar páginas ─────────────────────────────────────────────────────────────────

    def read(self, number):
        """La página, solo para leer. Quien quiera cambiarla debe pedirla con modify()."""
        self.stats.requested += 1
        if (page := self._active.get(number)) is not None:
            return page
        if (page := self._cache.get(number)) is not None:
            self._cache.move_to_end(number)
            return page
        page = bytearray(os.pread(self._fd, PAGE_SIZE, number * PAGE_SIZE))
        if len(page) < PAGE_SIZE:
            raise StorageError(f"la página {number} no está completa en {self.path}")
        self.stats.read += 1
        self._cache[number] = page
        self._shrink()
        return page

    def modify(self, number):
        """La página lista para cambiarla. La primera vez guarda una copia por si hay que deshacer."""
        page = self.read(number)
        if number not in self._before_statement:
            self._before_statement[number] = bytes(page)
            self._active[number] = page
            self._cache.pop(number, None)
        return page

    def allocate(self):
        """Entrega el número de una página en blanco: una libre si hay, o una nueva al final."""
        header = self.modify(0)
        _, count, free = HEADER.unpack_from(header)
        if free:
            page = self.modify(free)
            HEADER.pack_into(header, 0, MAGIC, count, NEXT_FREE.unpack_from(page)[0])
            page[:] = bytes(PAGE_SIZE)
            return free
        HEADER.pack_into(header, 0, MAGIC, count + 1, 0)
        self._before_statement[count] = None
        self._active[count] = bytearray(PAGE_SIZE)
        return count

    def free(self, number):
        """Devuelve una página. Las libres forman una lista enlazada que empieza en la cabecera."""
        header, page = self.modify(0), self.modify(number)
        _, count, first = HEADER.unpack_from(header)
        page[:] = bytes(PAGE_SIZE)
        NEXT_FREE.pack_into(page, 0, first)
        HEADER.pack_into(header, 0, MAGIC, count, number)

    @property
    def page_count(self):
        return HEADER.unpack_from(self.read(0))[1]

    def _shrink(self):
        while len(self._cache) > self.capacity:
            number, page = next(iter(self._cache.items()))
            if number in self._unsaved:  # permitido: su imagen ya está sincronizada en el log
                self._write(number, page, "evict.torn_page")
                self._unsaved.discard(number)
            # Se suelta al final: si la escritura falla, la única copia al día es la que está en memoria.
            del self._cache[number]

    def _write(self, number, page, torn_point):
        offset = number * PAGE_SIZE
        self.failpoints.hit(torn_point, lambda: write_at(self._fd, page[: PAGE_SIZE // 2], offset))
        write_at(self._fd, page, offset)
        self.stats.written += 1

    # ── Transacciones ────────────────────────────────────────────────────────────────────────────

    def end_statement(self):
        """La sentencia salió bien: lo que cambió pasa a ser parte de la transacción."""
        for number, image in self._before_statement.items():
            self._before_transaction.setdefault(number, image)
        self._before_statement = {}

    def undo_statement(self):
        self._restore(self._before_statement)
        self._before_statement = {}

    def commit(self):
        self.end_statement()
        if self._active:
            self.wal.commit(self._active)
        self._unsaved |= self._active.keys()
        self._cache.update(self._active)
        self._active, self._before_transaction = {}, {}
        self._shrink()
        if len(self._unsaved) >= self.checkpoint_pages or self.wal.size >= self.checkpoint_pages * PAGE_SIZE:
            self.checkpoint()

    def rollback(self):
        self.undo_statement()
        before, self._before_transaction = self._before_transaction, {}
        self._restore(before)

    def _restore(self, before):
        for number, image in before.items():
            del self._active[number]
            if image is None:  # la página no existía
                continue
            home = self._active if number in self._before_transaction else self._cache
            home[number] = bytearray(image)
        self._shrink()

    # ── Checkpoint y recuperación ────────────────────────────────────────────────────────────────

    def checkpoint(self):
        """Pone al día el archivo de datos y vacía el log. El orden de los pasos es lo que importa."""
        if self._active:
            raise StorageError("no se puede hacer checkpoint con una transacción abierta")
        hit = self.failpoints.hit
        hit("checkpoint.start")
        for number in sorted(self._unsaved):
            self._write(number, self._cache[number], "checkpoint.torn_page")
        hit("checkpoint.before_fsync")
        self._sync_data()
        hit("checkpoint.before_truncate")
        self._unsaved.clear()
        self.wal.reset()
        hit("checkpoint.end")

    def _recover(self):
        """Repite en el archivo de datos lo confirmado en el log. Devuelve cuántas páginas repuso."""
        if self.wal.size == 0:
            return 0
        pages = self.wal.committed_pages()
        for number, image in sorted(pages.items()):
            self._write(number, image, "recovery.torn_page")
        self._sync_data()
        self.failpoints.hit("recovery.before_truncate")
        self.wal.reset()
        return len(pages)

    def _sync_data(self):
        os.fsync(self._fd)
        self.stats.fsyncs += 1

    def close(self):
        """Suelta los archivos sin escribir nada; el cierre ordenado lo hace Database.close()."""
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
            if self.wal:
                self.wal.close()
