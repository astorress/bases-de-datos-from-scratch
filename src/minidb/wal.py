"""El log previo a la escritura (write-ahead log, WAL): la promesa de que lo confirmado no se pierde.

Protocolo: redo con imágenes completas de página, sin undo. Las reglas son cuatro:

1. Mientras la transacción está abierta, sus páginas viven solo en memoria. Nada sin confirmar llega al
   disco (política no-steal), así que tras un corte nunca hay que deshacer nada.
2. Al confirmar se agrega al log la imagen de cada página cambiada y al final un registro COMMIT, y se
   hace fsync. Cuando fsync vuelve, la transacción es durable. Antes de eso, no existió.
3. El archivo de datos se actualiza después y sin afán (política no-force): el log ya tiene la verdad.
4. Un checkpoint copia lo pendiente al archivo de datos, hace fsync y solo entonces vacía el log.

Al abrir se repiten las transacciones que tengan COMMIT. Como cada registro trae la página completa,
repetirlo dos veces deja lo mismo: si se va la luz durante la recuperación, basta con volver a empezar.

Registro: tipo (1 byte), transacción (4), página (4), largo (4), CRC-32 (4) y el contenido.
"""

import os
import struct
import zlib
from dataclasses import dataclass
from typing import NamedTuple

from .errors import StorageError

PREFIX = struct.Struct(">BIII")
CRC = struct.Struct(">I")
PAGE, COMMIT = 1, 2


@dataclass
class Stats:
    """Contadores de trabajo. A diferencia de los segundos, salen iguales en cualquier computador."""

    requested: int = 0  # páginas pedidas al pager, estuvieran o no en memoria
    read: int = 0       # páginas leídas del archivo de datos
    written: int = 0    # páginas escritas en el archivo de datos
    logged: int = 0     # imágenes de página escritas en el log
    fsyncs: int = 0     # veces que se esperó al disco

    def __sub__(self, other):
        return Stats(*(a - b for a, b in zip(vars(self).values(), vars(other).values())))


class LogRecord(NamedTuple):
    offset: int
    kind: str
    txn: int
    page: int
    image: bytes


def write_at(fd, data, offset):
    if os.pwrite(fd, data, offset) != len(data):
        raise StorageError("el sistema operativo no escribió todos los bytes (¿disco lleno?)")


class WAL:
    def __init__(self, path, failpoints, stats):
        self.fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        self.failpoints, self.stats = failpoints, stats
        self.size = self._synced = os.fstat(self.fd).st_size
        self._txn = 0

    def commit(self, pages):
        """Hace durable un conjunto de páginas {número: bytes}, todas o ninguna."""
        hit = self.failpoints.hit
        hit("commit.start")
        self._txn += 1
        for number, image in pages.items():
            self._append(PAGE, number, image, "wal.torn_page")
            self.stats.logged += 1
        hit("wal.before_commit")
        # El campo página del COMMIT lleva cuántas páginas tiene la transacción: sirve para comprobarla.
        self._append(COMMIT, len(pages), b"", "wal.torn_commit")
        # Sin fsync, los bytes pueden estar solo en la memoria del sistema operativo. Simulamos lo peor.
        hit("wal.before_fsync", lambda: os.ftruncate(self.fd, self._synced))
        self._sync()
        hit("wal.after_fsync")

    def _append(self, kind, page, content, torn_point):
        prefix = PREFIX.pack(kind, self._txn, page, len(content))
        record = prefix + CRC.pack(zlib.crc32(prefix + content)) + content
        self.failpoints.hit(torn_point, lambda: write_at(self.fd, record[: len(record) // 2], self.size))
        write_at(self.fd, record, self.size)
        self.size += len(record)

    def _sync(self):
        os.fsync(self.fd)
        self.stats.fsyncs += 1
        self._synced = self.size

    def records(self):
        """Registros válidos en orden. Se detiene en el primero cortado o dañado: ahí llegó el corte."""
        offset, head = 0, PREFIX.size + CRC.size
        while len(raw := os.pread(self.fd, head, offset)) == head:
            kind, txn, page, length = PREFIX.unpack_from(raw)
            if length > self.size:
                return
            content = os.pread(self.fd, length, offset + head)
            if len(content) < length or zlib.crc32(raw[: PREFIX.size] + content) != CRC.unpack_from(raw, PREFIX.size)[0]:
                return
            yield LogRecord(offset, "COMMIT" if kind == COMMIT else "PAGE", txn, page, content)
            offset += head + length

    def committed_pages(self):
        """La última imagen confirmada de cada página. Lo que no llegó a su COMMIT se ignora."""
        committed, pending = {}, {}
        for record in self.records():
            if record.kind == "PAGE":
                pending[record.page] = record.image
            else:
                if len(pending) != record.page:
                    break
                committed.update(pending)
                pending = {}
        return committed

    def reset(self):
        """Vacía el log. Solo se puede llamar cuando el archivo de datos ya quedó sincronizado."""
        os.ftruncate(self.fd, 0)
        self.size = 0
        self._sync()

    def close(self):
        os.close(self.fd)
