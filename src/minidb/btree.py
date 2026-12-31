"""Índice B+: de una clave a los RID de sus filas, leyendo una página por nivel.

Cada nodo es una página ranurada con las entradas en orden:

- hoja: celdas `clave + RID`; el campo `next` enlaza con la hoja de la derecha, para los rangos.
- nodo interno: celdas `separador + página hija`; el campo `extra` es la hija de más a la izquierda. Bajo
  la hija de cada separador están las entradas mayores o iguales que él.

Agregar el RID a la clave hace que todas las entradas sean distintas aunque la clave se repita, y así un
solo algoritmo sirve para índices únicos y no únicos.

La raíz nunca cambia de página (cuando se divide, su contenido se muda), de modo que el catálogo no se
toca. El borrado es perezoso: quita la entrada, pero no junta nodos medio vacíos. El árbol sigue siendo
correcto; lo que se pierde es espacio, y se recupera creando el índice de nuevo.
"""

import struct
from itertools import accumulate

from .errors import ConstraintError, StorageError
from .heap import INNER, LEAF, RID, SLOT, SlottedPage
from .pager import PAGE_SIZE
from .record import decode_key, encode_key

RID_BYTES, CHILD = struct.Struct(">IH"), struct.Struct(">I")
MAX_ENTRY = PAGE_SIZE // 4 - 32  # con cuatro entradas por página, dividir siempre deja dos mitades que caben
AFTER = b"\xff"  # mayor que cualquier marca de tipo o RID que pueda seguir a un prefijo de clave


class DuplicateKey(ConstraintError):
    """La clave ya existe en un índice único."""


class BPlusTree:
    def __init__(self, pager, root, unique=False, max_cells=None):
        """`max_cells` limita las entradas por nodo: sirve para ver divisiones con cinco claves."""
        self.pager, self.root, self.unique, self.max_cells = pager, root, unique, max_cells

    @classmethod
    def create(cls, pager, unique=False, max_cells=None):
        root = pager.allocate()
        SlottedPage.format(pager.modify(root), LEAF)
        return cls(pager, root, unique, max_cells)

    def _node(self, number):
        return SlottedPage(self.pager.read(number))

    # ── Buscar ───────────────────────────────────────────────────────────────────────────────────

    @staticmethod
    def _entry(node, i):
        return node.cell(i) if node.kind == LEAF else node.cell(i)[:-CHILD.size]

    @staticmethod
    def _child(node, i):
        """La hija a la derecha del separador `i`; con -1, la de más a la izquierda."""
        return node.extra if i < 0 else CHILD.unpack(node.cell(i)[-CHILD.size:])[0]

    def _count_below(self, node, target, or_equal=False):
        """Búsqueda binaria: cuántas entradas del nodo son menores (o iguales) que `target`."""
        low, high = 0, node.count
        tail = None if node.kind == LEAF else -CHILD.size  # en un nodo interno sobra la página hija
        while low < high:
            middle = (low + high) // 2
            entry = node.cell(middle)[:tail]
            if entry < target or or_equal and entry == target:
                low = middle + 1
            else:
                high = middle
        return low

    def _entries(self, low, high):
        """Entradas entre dos límites en bytes, bajando una vez y siguiendo las hojas enlazadas."""
        node = self._node(self.root)
        while node.kind == INNER:
            node = self._node(self._child(node, self._count_below(node, low, or_equal=True) - 1))
        at = self._count_below(node, low)
        while True:
            for i in range(at, node.count):
                entry = node.cell(i)
                if entry > high:
                    return
                yield entry
            if not node.next:
                return
            node, at = self._node(node.next), 0

    def scan(self, low=(), high=(), low_inclusive=True, high_inclusive=True):
        """(clave, RID) en orden. Los límites son tuplas y pueden ser solo un prefijo de la clave."""
        for entry in self._range(low, high, low_inclusive, high_inclusive):
            yield decode_key(entry[:-RID_BYTES.size]), RID(*RID_BYTES.unpack(entry[-RID_BYTES.size:]))

    def rids(self, low=(), high=(), low_inclusive=True, high_inclusive=True):
        """Como scan(), pero sin gastar tiempo en decodificar claves."""
        for entry in self._range(low, high, low_inclusive, high_inclusive):
            yield RID(*RID_BYTES.unpack(entry[-RID_BYTES.size:]))

    def _range(self, low, high, low_inclusive, high_inclusive):
        start = encode_key(low) + (b"" if low_inclusive else AFTER)
        end = encode_key(high) + (AFTER if high_inclusive else b"")
        return self._entries(start, end)

    def search(self, key):
        """Los RID de una clave (o de un prefijo, si el índice es compuesto)."""
        return list(self.rids(key, key))

    # ── Insertar ─────────────────────────────────────────────────────────────────────────────────

    def insert(self, key, rid):
        # En SQL dos NULL no se consideran iguales, así que un índice único los deja repetir.
        if self.unique and None not in key and self.search(key):
            raise DuplicateKey(f"la clave {key} ya existe")
        entry = encode_key(key) + RID_BYTES.pack(*rid)
        if len(entry) > MAX_ENTRY:
            raise StorageError(f"la clave ocupa {len(entry)} bytes; un índice admite hasta {MAX_ENTRY}")
        split = self._insert(self.root, entry)
        if split:
            self._grow(*split)

    def _insert(self, number, entry):
        """Inserta bajo el nodo. Si tuvo que dividirse, devuelve (separador, página nueva) para el padre."""
        node = self._node(number)
        if node.kind == LEAF:
            return self._add(number, self._count_below(node, entry), entry)
        at = self._count_below(node, entry, or_equal=True)
        split = self._insert(self._child(node, at - 1), entry)
        if split:
            separator, right = split
            return self._add(number, at, separator + CHILD.pack(right))

    def _add(self, number, at, cell):
        node = SlottedPage(self.pager.modify(number))
        if node.fits(len(cell)) and (self.max_cells is None or node.count < self.max_cells):
            node.insert_at(at, cell)
            return None
        cells = [content for _, content in node.cells()]
        cells.insert(at, cell)
        return self._split(node, cells)

    def _split(self, node, cells):
        """Reparte las celdas por mitades (en bytes) entre el nodo y una página nueva a su derecha."""
        sizes = list(accumulate(len(c) + SLOT.size for c in cells))
        cut = sum(size * 2 <= sizes[-1] for size in sizes)  # cuántas caben sin pasar de la mitad
        cut = min(max(cut, 1), len(cells) - 1)
        number = self.pager.allocate()
        page = self.pager.modify(number)
        if node.kind == LEAF:
            # El separador se copia hacia arriba: la entrada sigue viva en la hoja.
            separator = cells[cut]
            SlottedPage.format(page, LEAF, cells[cut:], next=node.next)
            SlottedPage.format(node.data, LEAF, cells[:cut], next=number)
        else:
            # En un nodo interno la celda del medio sube y no queda en ninguno de los dos.
            separator, child = cells[cut][:-CHILD.size], CHILD.unpack(cells[cut][-CHILD.size:])[0]
            SlottedPage.format(page, INNER, cells[cut + 1:], extra=child)
            SlottedPage.format(node.data, INNER, cells[:cut], extra=node.extra)
        return separator, number

    def _grow(self, separator, right):
        """La raíz se dividió: su mitad pasa a otra página y ella queda como padre de las dos."""
        left, root = self.pager.allocate(), self.pager.modify(self.root)
        self.pager.modify(left)[:] = root
        SlottedPage.format(root, INNER, [separator + CHILD.pack(right)], extra=left)

    # ── Borrar e inspeccionar ────────────────────────────────────────────────────────────────────

    def delete(self, key, rid):
        entry, number = encode_key(key) + RID_BYTES.pack(*rid), self.root
        while (node := self._node(number)).kind == INNER:
            number = self._child(node, self._count_below(node, entry, or_equal=True) - 1)
        at = self._count_below(node, entry)
        if at == node.count or node.cell(at) != entry:
            raise StorageError(f"el índice no tiene la entrada {key} → {rid}")
        SlottedPage(self.pager.modify(number)).remove_at(at)

    def levels(self):
        """El árbol por niveles, de la raíz a las hojas: [[(página, [claves]), ...], ...]."""
        result, level = [], [self.root]
        while level:
            nodes, below = [], []
            for number in level:
                node = self._node(number)
                keys = [decode_key(self._entry(node, i)[:-RID_BYTES.size]) for i in range(node.count)]
                nodes.append((number, keys))
                if node.kind == INNER:
                    below += [self._child(node, i) for i in range(-1, node.count)]
            result.append(nodes)
            level = below
        return result

    def height(self):
        """Cuántas páginas se leen para llegar de la raíz a una hoja, ambas incluidas."""
        node, height = self._node(self.root), 1
        while node.kind == INNER:
            node, height = self._node(node.extra), height + 1
        return height

    def pages(self):
        return [number for level in self.levels() for number, _ in level]
