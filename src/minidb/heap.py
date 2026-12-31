"""Páginas ranuradas y archivos heap: dónde queda guardada cada fila.

Una página ranurada resuelve cómo meter filas de distinto largo en un espacio fijo:

    | cabecera | ranura 0 | ranura 1 | ... →      libre      ← ... | fila 1 | fila 0 |

Las ranuras crecen hacia la derecha y las filas hacia la izquierda. Cada ranura dice dónde empieza su
fila y cuánto mide. Desde afuera una fila se nombra por su RID (página, ranura), así que la página puede
reacomodarse por dentro sin que ningún índice se entere.
"""

import struct
from typing import NamedTuple

from .errors import StorageError
from .pager import PAGE_SIZE

HEAP, LEAF, INNER = 1, 2, 3  # clases de página que usan este formato
HEADER = struct.Struct(">HHHxxII")  # clase, ranuras, inicio de los datos, página siguiente, extra
SLOTS_AT = HEADER.size
SLOT = struct.Struct(">HH")  # posición y largo; posición 0 significa ranura vacía
MAX_RECORD = PAGE_SIZE - SLOTS_AT - SLOT.size


class RID(NamedTuple):
    page: int
    slot: int


class SlottedPage:
    """Interpreta los 4 KB de una página. No guarda estado propio: todo está en los bytes."""

    __slots__ = ("data",)

    def __init__(self, data):
        self.data = data

    @classmethod
    def format(cls, data, kind, cells=(), next=0, extra=0):
        HEADER.pack_into(data, 0, kind, 0, PAGE_SIZE, next, extra)
        page = cls(data)
        for i, cell in enumerate(cells):
            page.insert_at(i, cell)
        return page

    def _field(position, format):  # genera la propiedad que lee y escribe un campo de la cabecera
        struct_ = struct.Struct(format)
        return property(lambda self: struct_.unpack_from(self.data, position)[0],
                        lambda self, value: struct_.pack_into(self.data, position, value))

    kind, count, start = _field(0, ">H"), _field(2, ">H"), _field(4, ">H")
    next, extra = _field(8, ">I"), _field(12, ">I")
    del _field

    def slot(self, i):
        return SLOT.unpack_from(self.data, SLOTS_AT + i * SLOT.size)

    def cell(self, i):
        offset, length = SLOT.unpack_from(self.data, SLOTS_AT + i * SLOT.size)
        return bytes(self.data[offset:offset + length])

    def cells(self):
        """(ranura, contenido) de las ranuras ocupadas."""
        return [(i, self.cell(i)) for i in range(self.count) if self.slot(i)[0]]

    def gap(self):
        """Bytes libres seguidos, entre las ranuras y los datos."""
        return self.start - SLOTS_AT - self.count * SLOT.size

    def fits(self, length):
        """¿Cabe algo de ese largo con su ranura, aunque haya que compactar?"""
        need = length + SLOT.size
        if self.gap() >= need:
            return True
        used = sum(self.slot(i)[1] for i in range(self.count))
        return PAGE_SIZE - SLOTS_AT - self.count * SLOT.size - used >= need

    def compact(self):
        """Junta las filas al final de la página para recuperar los huecos. Las ranuras no cambian."""
        cells, end = self.cells(), PAGE_SIZE
        for i, cell in cells:
            end -= len(cell)
            self.data[end:end + len(cell)] = cell
            SLOT.pack_into(self.data, SLOTS_AT + i * SLOT.size, end, len(cell))
        self.start = end

    def put(self, i, cell):
        """Escribe el contenido y apunta la ranura `i` (que ya existe) hacia él."""
        if self.gap() < len(cell):
            self.compact()
        self.start = start = self.start - len(cell)
        self.data[start:start + len(cell)] = cell
        SLOT.pack_into(self.data, SLOTS_AT + i * SLOT.size, start, len(cell))

    def clear(self, i):
        SLOT.pack_into(self.data, SLOTS_AT + i * SLOT.size, 0, 0)

    def insert_at(self, i, cell):
        """Abre la ranura `i` corriendo las siguientes. Así el B+ mantiene sus entradas en orden."""
        if self.gap() < len(cell) + SLOT.size:
            self.compact()
        at, end = SLOTS_AT + i * SLOT.size, SLOTS_AT + self.count * SLOT.size
        self.data[at + SLOT.size:end + SLOT.size] = self.data[at:end]
        self.clear(i)
        self.count += 1
        self.put(i, cell)

    def remove_at(self, i):
        at, end = SLOTS_AT + i * SLOT.size, SLOTS_AT + self.count * SLOT.size
        self.data[at:end - SLOT.size] = self.data[at + SLOT.size:end]
        self.count -= 1


class HeapFile:
    """Las filas de una tabla, sin ningún orden: una lista enlazada de páginas ranuradas.

    El campo `extra` de la primera página apunta a la última, para agregar sin recorrer la lista.
    """

    def __init__(self, pager, first_page):
        self.pager, self.first_page = pager, first_page
        self._with_holes = set()  # páginas donde se borró algo; es solo una pista y no se guarda en disco

    @classmethod
    def create(cls, pager):
        number = pager.allocate()
        SlottedPage.format(pager.modify(number), HEAP, extra=number)
        return cls(pager, number)

    def insert(self, record):
        if len(record) > MAX_RECORD:
            raise StorageError(f"la fila ocupa {len(record)} bytes y en una página caben {MAX_RECORD}")
        last = SlottedPage(self.pager.read(self.first_page)).extra
        for number in [*self._with_holes, last]:
            if SlottedPage(self.pager.read(number)).fits(len(record)):
                return self._place(number, record)
            self._with_holes.discard(number)
        number = self.pager.allocate()
        SlottedPage.format(self.pager.modify(number), HEAP)
        SlottedPage(self.pager.modify(last)).next = number
        SlottedPage(self.pager.modify(self.first_page)).extra = number
        return self._place(number, record)

    def _place(self, number, record):
        page = SlottedPage(self.pager.modify(number))
        slot = page.count
        if number in self._with_holes:  # aprovechar una ranura vacía antes de abrir otra
            slot = next((i for i in range(page.count) if not page.slot(i)[0]), page.count)
        if slot == page.count:
            page.insert_at(slot, record)
        else:
            page.put(slot, record)
        return RID(number, slot)

    def read(self, rid):
        return SlottedPage(self.pager.read(rid.page)).cell(rid.slot)

    def delete(self, rid):
        SlottedPage(self.pager.modify(rid.page)).clear(rid.slot)
        self._with_holes.add(rid.page)

    def update(self, rid, record):
        """Deja la fila en la misma página y ranura si cabe; si no, la muda. Devuelve el RID donde quedó."""
        page = SlottedPage(self.pager.modify(rid.page))
        page.clear(rid.slot)
        if page.fits(len(record)):
            page.put(rid.slot, record)
            return rid
        self._with_holes.add(rid.page)
        return self.insert(record)

    def pages(self):
        number = self.first_page
        while number:
            yield number
            number = SlottedPage(self.pager.read(number)).next

    def scan(self):
        """Todas las filas: (RID, bytes). Es el recorrido completo que un índice quiere evitar."""
        for number in self.pages():
            for slot, cell in SlottedPage(self.pager.read(number)).cells():
                yield RID(number, slot), cell
