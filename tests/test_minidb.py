"""Pruebas de minidb, de abajo hacia arriba: bytes, páginas, B+, recuperación, restricciones y SQL.

El juez de las consultas es SQLite: las mismas sentencias, en los dos motores, deben dar lo mismo.
"""

import itertools
import os
import random
import shutil
import signal
import sqlite3
import subprocess
import sys
from collections import Counter
from datetime import date, datetime

import pytest

from lab.dataset import SCHEMA, generate
from minidb import (
    FAILPOINTS,
    ConstraintError,
    Database,
    DatabaseLocked,
    FailPoints,
    SimulatedCrash,
    SQLError,
    StorageError,
)
from minidb.btree import MAX_ENTRY, BPlusTree, DuplicateKey
from minidb.heap import HEAP, MAX_RECORD, RID, HeapFile, SlottedPage
from minidb.pager import HEADER, NEXT_FREE, PAGE_SIZE, Pager
from minidb.record import coerce, decode_key, decode_row, encode_key, encode_row
from minidb.sql.lexer import is_complete
from minidb.sql.nodes import Binary, Literal
from minidb.sql.parser import parse
from minidb.wal import write_at


@pytest.fixture
def db(tmp_path):
    with Database(tmp_path / "test.db") as database:
        yield database


def check_integrity(db):
    """Cada índice dice lo mismo que su tabla y cada página tiene exactamente un dueño."""
    owned = [0]
    for table in db.catalog.tables.values():
        rows = dict(table.scan())
        owned += table.heap.pages()
        for index in table.indexes:
            entries = list(index.tree.scan())
            assert entries == sorted(entries, key=lambda e:
                                     (encode_key(e[0]), e[1]))
            assert {rid: key for key, rid in entries} == {rid: index.key(row) for rid, row in rows.items()}
            assert len(entries) == len(rows)
            owned += index.tree.pages()
    free = HEADER.unpack_from(db.pager.read(0))[2]
    while free:
        owned.append(free)
        free = NEXT_FREE.unpack_from(db.pager.read(free))[0]
    assert sorted(owned) == list(range(db.pager.page_count))


# ── Registros ────────────────────────────────────────────────────────────────────────────────────

SAMPLES = {
    "INTEGER": [0, 1, -1, 255, 256, 2**63 - 1, -(2**63)],
    "REAL": [0.0, 1.5, -1.5, 1e300, -1e300, 5e-324, -5e-324],
    "TEXT": ["", "a", "Ana", "Anabel", "ñandú", "a\0", "a\0b", "\0\0", "日本", "😀", "zz"],
    "BOOLEAN": [True, False],
    "DATE": [date.min, date(1970, 1, 1), date(2025, 12, 31), date.max],
}


def test_rows_round_trip():
    rng = random.Random(1)
    for _ in range(2_000):
        types = [rng.choice(list(SAMPLES)) for _ in range(rng.randint(1, 20))]
        row = tuple(None if rng.random() < 0.25 else rng.choice(SAMPLES[t]) for t in types)
        back = decode_row(encode_row(row, types), types)
        assert back == row and list(map(type, back)) == list(map(type, row))


def test_null_takes_one_bit():
    assert encode_row((None,) * 8, ["TEXT"] * 8) == b"\xff"
    assert len(encode_row((None,) * 9, ["INTEGER"] * 9)) == 2


@pytest.mark.parametrize("type_", SAMPLES)
def test_key_bytes_sort_like_values(type_):
    values = [None, *sorted(SAMPLES[type_])]
    assert sorted(encode_key((v,)) for v in values) == [encode_key((v,)) for v in values]
    # En una clave compuesta manda la primera columna, aunque sus valores tengan distinto largo.
    pairs = [(a, b) for a in values for b in (None, -5, 7)]
    assert sorted(pairs, key=encode_key) == pairs
    assert all(decode_key(encode_key(pair)) == pair for pair in pairs)


def test_coerce_respects_domains():
    assert coerce(3, "REAL") == 3.0 and type(coerce(3, "REAL")) is float
    assert coerce("2025-02-28", "DATE") == coerce(datetime(2025, 2, 28), "DATE") == date(2025, 2, 28)
    for value, type_ in [(True, "INTEGER"), (1.0, "INTEGER"), ("1", "INTEGER"), (2**63, "INTEGER"), (1, "TEXT"),
                         (1, "BOOLEAN"), (float("nan"), "REAL"), ("2025-02-30", "DATE"),
                         (datetime(2025, 1, 1, 8), "DATE")]:
        with pytest.raises(SQLError):
            coerce(value, type_)


# ── Páginas, heap y pager ────────────────────────────────────────────────────────────────────────


def test_slotted_page_against_a_dict():
    rng, page, model = random.Random(2), SlottedPage.format(bytearray(PAGE_SIZE), HEAP), {}
    for _ in range(5_000):
        if model and rng.random() < 0.5:
            slot = rng.choice(list(model))
            page.clear(slot)
            del model[slot]
            if page.fits(size := rng.randint(1, 300)) and rng.random() < 0.7:
                model[slot] = rng.randbytes(size)
                page.put(slot, model[slot])
        elif page.fits(size := rng.randint(1, 300)) and page.count < 200:
            model[page.count] = rng.randbytes(size)
            page.insert_at(page.count, model[page.count])
        assert dict(page.cells()) == model


def test_heap_against_a_dict(tmp_path):
    pager, rng, model = Pager(tmp_path / "h", capacity=4), random.Random(3), {}
    heap = HeapFile.create(pager)
    for step in range(6_000):
        action, record = rng.random(), rng.randbytes(rng.choice([5, 40, 400, MAX_RECORD]) if rng.random() < 0.1
                                                     else rng.randint(1, 120))
        if action < 0.5 or not model:
            rid = heap.insert(record)
            assert rid not in model
            model[rid] = record
        elif action < 0.75:
            rid = rng.choice(list(model))
            heap.delete(rid)
            del model[rid]
        else:
            rid = rng.choice(list(model))
            del model[rid]
            rid = heap.update(rid, record)
            assert rid not in model
            model[rid] = record
        if step % 500 == 0:
            pager.commit()
            assert dict(heap.scan()) == model
    assert dict(heap.scan()) == model
    assert all(heap.read(rid) == record for rid, record in model.items())
    with pytest.raises(StorageError):
        heap.insert(bytes(MAX_RECORD + 1))
    pager.close()


def test_cache_counts_and_no_steal(tmp_path):
    with Database(tmp_path / "c", cache_pages=8) as db:
        db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, body TEXT)")
        db.checkpoint()
        size = os.path.getsize(tmp_path / "c")
        db.execute("BEGIN")
        db.executemany("INSERT INTO t VALUES (?, ?)", [(i, "x" * 500) for i in range(300)])
        # La transacción ocupa mucho más que la caché y aun así nada suyo ha llegado al disco.
        assert db.stats.written > 0 and os.path.getsize(tmp_path / "c") == size
        assert os.path.getsize(tmp_path / "c.wal") == 0
        db.execute("COMMIT")
        assert len(db.pager._cache) <= 8
        first, second = db.execute("SELECT COUNT(*) FROM t").stats, db.execute("SELECT body FROM t WHERE id = 7").stats
        assert first.read > 30 and second.requested < 10
        check_integrity(db)


# ── Árbol B+ ─────────────────────────────────────────────────────────────────────────────────────


def test_btree_splits_in_halves(tmp_path):
    """El mismo árbol que sale a mano: con cuatro entradas, dos quedan a cada lado."""
    pager = Pager(tmp_path / "t")
    tree = BPlusTree.create(pager, max_cells=3)
    for page, key in enumerate([40, 10, 20, 30, 50, 60, 80, 70, 100, 90], start=1):
        tree.insert((key,), RID(page, 0))
    assert [[[k for (k,) in keys] for _, keys in level] for level in tree.levels()] == [
        [[70]], [[30, 50], [90]], [[10, 20], [30, 40], [50, 60], [70, 80], [90, 100]]]
    pager.close()


@pytest.mark.parametrize("max_cells", [3, 4, 50, None])
@pytest.mark.parametrize("unique", [True, False])
def test_btree_against_a_dict(tmp_path, unique, max_cells):
    pager, rng, model = Pager(tmp_path / "b"), random.Random(4), {}
    tree = BPlusTree.create(pager, unique, max_cells)
    space = 4_000 if unique else 300
    for step in range(5_000):
        key = (rng.randrange(space), rng.choice(["a", "b", None]) if not unique else "x" * rng.randrange(60))
        if unique:
            key = key[:1]
        rid = RID(rng.randrange(1, 1 << 32) % 0xFEFFFFFF, rng.randrange(1 << 16))
        rids = model.setdefault(key, set())
        if rng.random() < 0.65:
            if unique and rids:
                with pytest.raises(DuplicateKey):
                    tree.insert(key, rid)
            elif rid not in rids:
                tree.insert(key, rid)
                rids.add(rid)
        elif rids:
            victim = min(rids)
            tree.delete(key, victim)
            rids.remove(victim)
        if step % 1_000 == 0:
            pager.commit()
    everything = sorted(((k, r) for k, rids in model.items() for r in rids), key=lambda e: (encode_key(e[0]), e[1]))
    assert list(tree.scan()) == everything
    for key in rng.sample(list(model), 100):
        assert set(tree.search(key)) == model[key]
    for width in [0, 1, 2, 5, 20] * 12 + [space] * 5:  # rangos cortos en muchos sitios, y unos pocos largos
        low = rng.randrange(space)
        high = low + rng.randint(0, width)
        for a, b in itertools.product([True, False], repeat=2):
            expected = [e for e in everything
                        if (low <= e[0][0] if a else low < e[0][0]) and (e[0][0] <= high if b else e[0][0] < high)]
            assert list(tree.scan((low,), (high,), a, b)) == expected
    assert len(tree.levels()) == tree.height()
    if max_cells:
        assert all(len(keys) <= max_cells for level in tree.levels() for _, keys in level)
    pager.close()


@pytest.mark.parametrize("order", ["up", "down", "random"])
def test_btree_long_keys_in_any_order(tmp_path, order):
    pager = Pager(tmp_path / "b")
    tree = BPlusTree.create(pager, unique=True)
    rng = random.Random(5)
    keys = [(f"{i:05d}" + "k" * rng.choice([0, 10, MAX_ENTRY - 14]),) for i in range(600)]
    inserts = {"up": keys, "down": keys[::-1], "random": rng.sample(keys, len(keys))}[order]
    for i, key in enumerate(inserts):
        tree.insert(key, RID(1, i))
    assert [key for key, _ in tree.scan()] == keys
    with pytest.raises(StorageError):
        tree.insert(("k" * MAX_ENTRY,), RID(1, 1))
    pager.close()


# ── Durabilidad y recuperación ───────────────────────────────────────────────────────────────────

BEFORE = {i: 100 for i in range(100)}
AFTER = {i: 50 if i < 50 else 100 if i < 100 else 7 for i in range(160)}
DURABLE = {"wal.after_fsync", "evict.torn_page", "checkpoint.start", "checkpoint.torn_page", "checkpoint.before_fsync",
           "checkpoint.before_truncate", "checkpoint.end", "recovery.torn_page", "recovery.before_truncate"}


def accounts(path):
    with Database(path) as db:
        check_integrity(db)
        return dict(db.execute("SELECT id, balance FROM accounts").rows)


@pytest.fixture(scope="module")
def bank(tmp_path_factory):
    path = tmp_path_factory.mktemp("bank") / "bank"
    with Database(path) as db:
        # La nota larga y única ocupa espacio en la tabla y en su índice: pocas filas, muchas páginas.
        db.execute("CREATE TABLE accounts (id INTEGER PRIMARY KEY, balance INTEGER NOT NULL, note TEXT UNIQUE)")
        db.executemany("INSERT INTO accounts VALUES (?, ?, ?)", [(i, b, f"{i:0200d}") for i, b in BEFORE.items()])
    return path


class CountingFailPoints(FailPoints):
    """No corta nada: cuenta cuántas veces se pasa por cada punto."""

    def __init__(self):
        super().__init__()
        self.passes = Counter()

    def hit(self, name, last_words=None):
        self.passes[name] += 1


def transfer(path, name="", hits=0, failpoints=None):
    """Corre la transacción BEFORE -> AFTER, un checkpoint y el cierre. Devuelve si la luz se fue."""
    # Con la caché mínima casi todo sale por evict; para que el checkpoint tenga qué copiar debe caber.
    db = Database(path, cache_pages=256 if name.startswith("checkpoint") else 4, failpoints=failpoints)
    if name and not failpoints:
        db.failpoints.arm(name, hits)
    elif failpoints:
        failpoints.passes.clear()  # lo que pasó al abrir no cuenta: el punto se arma con la base abierta
    try:
        with db.transaction():
            db.execute("UPDATE accounts SET balance = balance / 2 WHERE id < 50")
            db.executemany("INSERT INTO accounts VALUES (?, 7, ?)", [(i, f"{i:0200d}") for i in range(100, 160)])
        db.checkpoint()
        db.close()
    except SimulatedCrash:
        with pytest.raises(StorageError):
            db.execute("SELECT 1")  # la conexión murió
        return True
    return False


@pytest.mark.parametrize("name", [f for f in FAILPOINTS if not f.startswith("recovery")])
def test_crash_at_every_failpoint_every_time(bank, tmp_path, name):
    shutil.copy(bank, tmp_path / "whole")
    counter = CountingFailPoints()
    assert not transfer(tmp_path / "whole", name, failpoints=counter)
    assert accounts(tmp_path / "whole") == AFTER
    passes = counter.passes[name]
    assert passes >= (10 if name.endswith("torn_page") else 1)
    for hits in range(1, passes + 1):
        path = tmp_path / f"copy{hits}"
        shutil.copy(bank, path)
        assert transfer(path, name, hits), f"no hubo corte en el paso {hits} de {passes}"
        assert accounts(path) == (AFTER if name in DURABLE else BEFORE)
        assert accounts(path) == (AFTER if name in DURABLE else BEFORE)  # y abrir otra vez no cambia nada


def test_crash_during_recovery(bank, tmp_path):
    """Se cae una y otra vez mientras se recupera, siempre sobre el mismo archivo, y al final no falta nada."""
    path = tmp_path / "copy"
    shutil.copy(bank, path)
    assert transfer(path, "wal.after_fsync", 1)
    for suffix in ("", ".wal"):
        shutil.copy(f"{path}{suffix}", f"{tmp_path / 'whole'}{suffix}")
    with Database(tmp_path / "whole") as db:
        pages = db.pager.recovered_pages
    assert pages >= 10
    # Cada intento avanza una página más; por before_truncate se pasa una sola vez en cada apertura.
    for name, hits in [("recovery.torn_page", i) for i in range(1, pages + 1)] + [("recovery.before_truncate", 1)] * 3:
        failpoints = FailPoints()
        failpoints.arm(name, hits)
        with pytest.raises(SimulatedCrash):
            Database(path, failpoints=failpoints)
        assert os.path.getsize(f"{path}.wal") > 0
    assert accounts(path) == AFTER


def test_unsynced_data_pages_do_not_matter(bank, tmp_path):
    """Si el corte llega antes del fsync de datos, esas páginas pueden quedar con cualquier basura."""
    path = tmp_path / "copy"
    shutil.copy(bank, path)
    before = path.read_bytes()
    assert transfer(path, "checkpoint.before_fsync", 1)
    after = bytearray(path.read_bytes())
    for at in range(0, len(after), PAGE_SIZE):
        if after[at:at + PAGE_SIZE] != before[at:at + PAGE_SIZE]:
            after[at:at + PAGE_SIZE] = os.urandom(PAGE_SIZE)
    path.write_bytes(after)
    assert accounts(path) == AFTER


def test_log_cut_or_damaged_anywhere_leaves_a_prefix(tmp_path):
    """Con el log cortado en cualquier byte se recupera un prefijo de las transacciones, nunca un pedazo."""
    failpoints, sizes = FailPoints(), []
    db = Database(tmp_path / "db", failpoints=failpoints)
    db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, batch INTEGER)")
    db.checkpoint()
    for batch in range(6):
        db.executemany("INSERT INTO t VALUES (?, ?)", [(batch * 100 + i, batch) for i in range(50)])
        sizes.append(db.pager.wal.size)
    failpoints.arm("checkpoint.start")
    with pytest.raises(SimulatedCrash):
        db.close()
    log, rng = (tmp_path / "db.wal").read_bytes(), random.Random(6)
    assert len(log) == sizes[-1]
    cuts = [0, 1, 16, 17, 20, *sizes, *(s - 1 for s in sizes), *(s + 1 for s in sizes), *rng.sample(range(len(log)), 40)]
    for cut, damage in [(c, False) for c in cuts] + [(c, True) for c in rng.sample(range(len(log)), 40)]:
        shutil.copy(tmp_path / "db", tmp_path / "copy")
        content = bytearray(log if damage else log[:cut])
        if damage:
            content[cut] ^= 0x40
        (tmp_path / "copy.wal").write_bytes(content)
        complete = sum(size <= cut for size in sizes)
        with Database(tmp_path / "copy") as copy:
            found = copy.execute("SELECT batch, COUNT(*) FROM t GROUP BY batch ORDER BY batch").rows
            assert found == [(batch, 50) for batch in range(complete)]
            check_integrity(copy)


def test_crash_while_creating_the_database(tmp_path):
    for name in ("commit.start", "wal.torn_page", "wal.torn_commit", "wal.before_fsync", "wal.after_fsync"):
        failpoints = FailPoints()
        failpoints.arm(name)
        with pytest.raises(SimulatedCrash):
            Database(tmp_path / name, failpoints=failpoints)
        with Database(tmp_path / name) as db:
            assert db.execute("SELECT COUNT(*) FROM minidb_tables").scalar() == 4
            check_integrity(db)


def test_kill_minus_nine(tmp_path):
    """Un proceso de verdad, muerto de verdad: todo lo que alcanzó a anunciar tiene que estar."""
    program = """if True:
        import sys
        from minidb import Database
        db = Database(sys.argv[1], checkpoint_pages=20)
        db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, twin INTEGER)")
        for i in range(1_000_000):
            db.execute("INSERT INTO t VALUES (?, ?), (?, ?)", [2 * i, i, 2 * i + 1, i])
            print(i, flush=True)
    """
    process = subprocess.Popen([sys.executable, "-c", program, tmp_path / "k"], stdout=subprocess.PIPE, text=True)
    for line in process.stdout:
        if int(line) == 150:
            process.send_signal(signal.SIGKILL)
            break
    announced = max([150, *(int(x) for x in process.stdout.read().split("\n")[:-1])])
    process.wait()
    with Database(tmp_path / "k") as db:
        total = db.execute("SELECT COUNT(*), COUNT(DISTINCT twin) FROM t").rows[0]
        assert total[0] == 2 * total[1] and total[1] in (announced + 1, announced + 2)
        check_integrity(db)


def broken(*args):
    raise OSError("disco dañado")


@pytest.mark.parametrize("action", ["INSERT", "checkpoint", "close"])
def test_failed_fsync_kills_the_connection(tmp_path, monkeypatch, action):
    """Repetir un fsync que falló no sirve: nadie puede vaciar el log después de eso."""
    db = Database(tmp_path / "f")
    db.executescript("CREATE TABLE t (id INTEGER); INSERT INTO t VALUES (1)")
    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", broken)
        with pytest.raises(StorageError):
            db.execute("INSERT INTO t VALUES (2)") if action == "INSERT" else getattr(db, action)()
    with pytest.raises(StorageError):
        db.execute("SELECT * FROM t")
    assert os.path.getsize(tmp_path / "f.wal") > 0
    with Database(tmp_path / "f") as again:  # el candado también se soltó
        assert (1,) in again.execute("SELECT * FROM t").rows
        check_integrity(again)


def test_interrupted_commit_kills_the_connection(tmp_path, monkeypatch):
    """Un Ctrl-C a mitad del commit no deja viva una conexión que crea cosas que el disco no sabe."""
    for writes in itertools.count():
        db, left = Database(tmp_path / str(writes)), [writes]
        db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")

        def interrupted(fd, data, offset, left=left):
            if left[0] == 0:
                raise KeyboardInterrupt
            left[0] -= 1
            return write_at(fd, data, offset)
        with monkeypatch.context() as patch:
            patch.setattr("minidb.wal.write_at", interrupted)
            try:
                db.execute("INSERT INTO t VALUES (1)")
                break
            except KeyboardInterrupt:
                pass
        with pytest.raises(StorageError):
            db.execute("INSERT INTO t VALUES (2)")
        with Database(tmp_path / str(writes)) as again:
            assert again.execute("SELECT * FROM t").rows == []
            check_integrity(again)
    db.close()
    assert writes >= 3  # al menos la tabla, el índice y el COMMIT


def test_failed_eviction_does_not_lose_the_page(tmp_path, monkeypatch):
    """Si no se puede escribir una página confirmada para sacarla de la caché, tiene que quedarse en ella."""
    with Database(tmp_path / "e", cache_pages=3) as db:
        db.execute("CREATE TABLE t (id INTEGER, body TEXT)")
        db.executemany("INSERT INTO t VALUES (?, ?)", [(i, "x" * 900) for i in range(40)])
        db.execute("UPDATE t SET id = id + 1000 WHERE id < 8")
        assert db.pager._unsaved & db.pager._cache.keys()
        with monkeypatch.context() as patch:
            patch.setattr("minidb.pager.write_at", broken)
            with pytest.raises(StorageError):
                db.execute("SELECT COUNT(*) FROM t")
        assert db.execute("SELECT SUM(id) FROM t").scalar() == sum(range(40)) + 8_000
        check_integrity(db)


def test_only_one_connection(tmp_path):
    with Database(tmp_path / "l"), pytest.raises(DatabaseLocked):
        Database(tmp_path / "l")
    Database(tmp_path / "l").close()
    (tmp_path / "other").write_bytes(b"hola" * 2_000)
    with pytest.raises(StorageError):
        Database(tmp_path / "other")


# ── Transacciones y restricciones ────────────────────────────────────────────────────────────────


def test_rollback_and_statement_atomicity(db):
    db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v INTEGER CHECK (v < 10))")
    with pytest.raises(ConstraintError):
        db.execute("INSERT INTO t VALUES (1, 1), (2, 2), (1, 3)")
    assert len(db.execute("SELECT * FROM t")) == 0
    db.execute("BEGIN")
    db.execute("INSERT INTO t VALUES (1, 1), (2, 2)")
    with pytest.raises(ConstraintError):
        db.execute("UPDATE t SET v = v + 8")  # falla en la segunda fila; la primera vuelve a como estaba
    db.execute("CREATE TABLE other (id INTEGER)")
    assert db.execute("SELECT * FROM t").rows == [(1, 1), (2, 2)]
    db.execute("ROLLBACK")
    assert len(db.execute("SELECT * FROM t")) == 0
    with pytest.raises(SQLError):
        db.execute("SELECT * FROM other")  # el CREATE TABLE también se deshizo
    with pytest.raises(ZeroDivisionError), db.transaction():
        db.execute("INSERT INTO t VALUES (5, 5)")
        raise ZeroDivisionError
    with db.transaction():
        db.execute("INSERT INTO t VALUES (6, 6)")
    assert db.execute("SELECT * FROM t").rows == [(6, 6)]
    for wrong in ("COMMIT", "ROLLBACK"):
        with pytest.raises(SQLError):
            db.execute(wrong)
    check_integrity(db)


def test_close_without_commit_loses_the_transaction(tmp_path):
    with Database(tmp_path / "x") as db:
        db.execute("CREATE TABLE t (id INTEGER)")
        db.execute("BEGIN")
        db.execute("INSERT INTO t VALUES (1)")
    with Database(tmp_path / "x") as db:
        assert db.execute("SELECT COUNT(*) FROM t").scalar() == 0


def fails(db, error, *statements):
    for statement in statements:
        with pytest.raises(error):
            db.execute(statement)
        check_integrity(db)


def test_constraints(db):
    db.executescript("""
        CREATE TABLE p (a INTEGER, b TEXT, c INTEGER UNIQUE, d REAL NOT NULL CHECK (d > 0), PRIMARY KEY (a, b));
        INSERT INTO p VALUES (1, 'x', NULL, 1), (1, 'y', NULL, 2.5), (2, 'x', 7, 3);
    """)
    fails(db, ConstraintError, "INSERT INTO p VALUES (1, 'x', 9, 1)", "INSERT INTO p VALUES (NULL, 'x', 9, 1)",
          "INSERT INTO p VALUES (3, 'x', 7, 1)", "INSERT INTO p VALUES (3, 'x', 9, 0)", "INSERT INTO p (a, b) VALUES (3, 'z')",
          "UPDATE p SET c = 7", "UPDATE p SET a = 1 WHERE a = 2", "UPDATE p SET b = NULL")
    fails(db, SQLError, "INSERT INTO p VALUES ('1', 'x', 9, 1)", "INSERT INTO p VALUES (1.5, 'x', 9, 1)",
          "INSERT INTO p VALUES (1, 'z', 9)", "INSERT INTO p (a, a) VALUES (1, 2)", "UPDATE p SET a = 1, a = 2")
    # La unicidad se mira al final de la sentencia: correr todas las claves un puesto es válido.
    db.execute("CREATE TABLE s (id INTEGER PRIMARY KEY)")
    db.execute("INSERT INTO s VALUES (1), (2), (3)")
    db.execute("UPDATE s SET id = id + 1")
    assert db.execute("SELECT id FROM s ORDER BY id").rows == [(2,), (3,), (4,)]
    check_integrity(db)


@pytest.mark.parametrize("with_index", [False, True])
def test_referential_integrity(db, with_index):
    db.executescript("""
        CREATE TABLE parent (a INTEGER, b INTEGER, code TEXT UNIQUE, PRIMARY KEY (a, b));
        CREATE TABLE child (id INTEGER PRIMARY KEY, y INTEGER, x INTEGER, code TEXT REFERENCES parent (code),
                            FOREIGN KEY (y, x) REFERENCES parent (b, a));
        INSERT INTO parent VALUES (1, 2, 'uno'), (3, 4, 'dos'), (5, 6, NULL);
        INSERT INTO child VALUES (1, 2, 1, 'uno'), (2, NULL, 99, NULL), (3, 4, 3, NULL);
    """)
    if with_index:
        db.execute("CREATE INDEX child_parent ON child (x, y)")
        db.execute("CREATE INDEX child_code ON child (code)")
    fails(db, ConstraintError, "INSERT INTO child VALUES (4, 1, 2, NULL)", "INSERT INTO child VALUES (4, 2, 1, 'tres')",
          "UPDATE child SET x = 9 WHERE id = 1", "DELETE FROM parent WHERE a = 1", "DELETE FROM parent",
          "UPDATE parent SET a = 9 WHERE a = 3", "UPDATE parent SET code = 'x' WHERE a = 1", "DROP TABLE parent")
    db.execute("DELETE FROM parent WHERE a = 5")
    db.execute("UPDATE parent SET code = 'nuevo' WHERE a = 3")  # nadie apuntaba a ese código
    db.execute("DELETE FROM child WHERE id = 3")
    db.execute("DELETE FROM parent WHERE a = 3")
    assert db.execute("SELECT a FROM parent").rows == [(1,)]
    db.executescript("DROP TABLE child; DROP TABLE parent")
    check_integrity(db)


def test_self_reference_is_checked_at_the_end(db):
    db.execute("CREATE TABLE emp (id INTEGER PRIMARY KEY, boss INTEGER REFERENCES emp)")
    db.execute("INSERT INTO emp VALUES (2, 1), (1, NULL), (3, 3)")
    fails(db, ConstraintError, "DELETE FROM emp WHERE id = 1", "INSERT INTO emp VALUES (4, 5)")
    assert db.execute("DELETE FROM emp WHERE id < 3").rowcount == 2
    db.execute("DROP TABLE emp")


def test_catalog_is_made_of_tables(tmp_path):
    with Database(tmp_path / "c") as db:
        db.executescript(SCHEMA.replace("timestamp", "text"))
        db.execute("CREATE INDEX books_category ON books (category, price)")
        db.execute('CREATE TABLE "Raro" ("Con Espacio" INTEGER CHECK ("Con Espacio" <> 3), "select" DATE)')
        db.execute("CREATE VIEW cheap AS SELECT title FROM books WHERE price < 30000")
    with Database(tmp_path / "c") as db:  # todo se vuelve a leer de las filas del catálogo
        tables = db.execute("SELECT table_name FROM minidb_tables WHERE kind = 'table' ORDER BY table_name").rows
        assert [t for t, in tables] == ["Raro", "authors", "book_authors", "books", "customers", "events",
                                        "order_items", "orders"]
        assert db.execute("""SELECT column_name, type FROM minidb_columns WHERE table_name = 'minidb_columns'
                             ORDER BY position LIMIT 2""").rows == [("table_name", "TEXT"), ("position", "INTEGER")]
        assert db.execute("SELECT columns FROM minidb_indexes WHERE index_name = 'books_category'").scalar() == "category, price"
        fails(db, ConstraintError, 'INSERT INTO "Raro" VALUES (3, NULL)', "INSERT INTO book_authors VALUES (1, 1)",
              "INSERT INTO books VALUES (1, 'i', 't', 'c', 0, 1)", "DROP INDEX books_pkey")
        fails(db, SQLError, "DELETE FROM minidb_tables", "CREATE TABLE minidb_x (a INTEGER)", "CREATE TABLE books (a TEXT)",
              "INSERT INTO cheap VALUES ('x')", "CREATE TABLE z (a INTEGER REFERENCES books (title))",
              "CREATE TABLE z (a TEXT REFERENCES books)", "CREATE TABLE z (a TEXT, a TEXT)", "DROP TABLE nada",
              "CREATE TABLE z (a TEXT CHECK (b > 1))", "CREATE VIEW v AS SELECT nada FROM books")
        db.execute("DROP TABLE IF EXISTS nada")
        db.execute("DROP INDEX books_category")
        db.execute("DROP VIEW cheap")


def test_dropped_pages_are_reused(db):
    for _ in range(4):
        db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, body TEXT)")
        db.executemany("INSERT INTO t VALUES (?, ?)", [(i, "x" * 200) for i in range(300)])
        pages = db.pager.page_count
        db.execute("DROP TABLE t")
        check_integrity(db)
    assert pages == db.pager.page_count < 40


# ── SQL contra SQLite ────────────────────────────────────────────────────────────────────────────


def plain(value):
    if isinstance(value, date):
        return value.isoformat()
    return round(value, 6) if isinstance(value, float) else value


class Both:
    """minidb y SQLite con los mismos datos."""

    def __init__(self, path):
        self.mini, self.lite = Database(path, cache_pages=64), sqlite3.connect(":memory:", isolation_level=None)
        self.lite.execute("PRAGMA case_sensitive_like = ON")
        self.lite.execute("PRAGMA foreign_keys = ON")

    def script(self, sql):
        self.mini.executescript(sql)
        self.lite.executescript(sql)

    def load(self, table, rows):
        sql = f"INSERT INTO {table} VALUES ({', '.join('?' * len(rows[0]))})"
        self.mini.executemany(sql, rows)
        self.lite.executemany(sql, [[plain(v) for v in row] for row in rows])

    def same(self, sql, params=(), ordered=None):
        ordered = "ORDER BY" in sql if ordered is None else ordered
        result = self.mini.execute(sql, params)
        naive = list(self.mini.plan(sql, params, optimized=False))
        expected = [tuple(map(plain, row)) for row in self.lite.execute(sql, [plain(p) for p in params])]
        for rows in (result.rows, naive):
            got = [tuple(map(plain, row)) for row in rows]
            if not ordered:
                got, expected = sorted(got, key=repr), sorted(expected, key=repr)
            assert got == expected, f"{sql}\n" + "\n".join(self.mini.plan(sql, params).explain())
        return result


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    both = Both(tmp_path_factory.mktemp("store") / "store")
    both.script(SCHEMA.replace("timestamp", "text"))
    load_bookstore(both.load, generate(60, 40, 250, 200))
    both.script("""CREATE INDEX books_category ON books (category, price);
                   CREATE INDEX orders_customer ON orders (customer_id);
                   CREATE VIEW sales AS SELECT o.order_id, o.customer_id, i.book_id, i.quantity * i.unit_price AS amount
                       FROM orders o JOIN order_items i ON i.order_id = o.order_id WHERE o.status <> 'cancelado';
                   CREATE VIEW by_book AS SELECT book_id, SUM(amount) AS total, COUNT(*) AS n FROM sales GROUP BY book_id""")
    yield both
    both.mini.close()


def load_bookstore(load, data):
    for name in data.tables():
        load(name, [tuple(str(v) if k in ("ordered_at", "happened_at") else v.date() if k == "signup_date" else v
                          for k, v in record.items()) for record in data.records(name)])


QUERIES = """
SELECT 1 + 1, 7 / 2, -7 / 2, -7 % 3, 7 / 2.0, 'a' || 'b', NULL, 2 + 3 * 4 - 1, (2 + 3) * 4, -(-3)
SELECT * FROM books
SELECT b.*, b.price * 2 AS doble FROM books b WHERE b.stock > 50
SELECT title FROM books WHERE book_id = 7
SELECT title FROM books WHERE 7 = book_id AND price > 0
SELECT title FROM books WHERE book_id = 7 AND book_id = 8
SELECT title, price FROM books WHERE book_id > 10 AND book_id <= 20 ORDER BY price DESC, title
SELECT title FROM books WHERE book_id > 10.5
SELECT title FROM books WHERE book_id BETWEEN 5 AND 9 ORDER BY 1
SELECT title FROM books WHERE category = 'Novela' AND price < 90000 ORDER BY title
SELECT title FROM books WHERE category = 'Novela' AND price >= 50000 AND price < 90000 AND stock > 10 ORDER BY title
SELECT title FROM books WHERE category > 'H' ORDER BY title
SELECT title FROM books WHERE category NOT IN ('Novela', 'Cuento') AND NOT price > 60000 ORDER BY title
SELECT title FROM books WHERE title LIKE 'El %' AND title NOT LIKE '%papel' ORDER BY title
SELECT title FROM books WHERE title LIKE '_a %' ORDER BY title
SELECT UPPER(status), LENGTH(status) FROM orders WHERE order_id < 9 ORDER BY order_id
SELECT DISTINCT city FROM customers
SELECT DISTINCT category, stock > 50 AS mucho FROM books ORDER BY category, mucho
SELECT name FROM customers WHERE signup_date >= '2023-06-01' AND signup_date < '2023-09-01' ORDER BY customer_id
SELECT signup_date, COUNT(*) FROM customers GROUP BY signup_date ORDER BY signup_date DESC
SELECT COUNT(*), SUM(price), AVG(price), MIN(title), MAX(title), COUNT(DISTINCT category) FROM books
SELECT COUNT(*), SUM(price), AVG(price), MIN(price) FROM books WHERE price < 0
SELECT category, COUNT(*) FROM books WHERE price < 0 GROUP BY category
SELECT category, COUNT(*) AS n, AVG(price) FROM books GROUP BY category HAVING COUNT(*) > 3 ORDER BY n DESC, category
SELECT category AS c, MAX(price) - MIN(price) FROM books GROUP BY c ORDER BY 2, 1
SELECT stock / 10, COUNT(*) FROM books GROUP BY stock / 10 ORDER BY stock / 10
SELECT stock / 10 AS decena, SUM(price) + 1 FROM books GROUP BY 1 HAVING SUM(price) > 100000 ORDER BY decena
SELECT category FROM books GROUP BY category ORDER BY SUM(stock) DESC, category LIMIT 3
SELECT COUNT(*) FROM books HAVING COUNT(*) > 1000
SELECT c.name, o.order_id FROM customers c JOIN orders o ON o.customer_id = c.customer_id
SELECT c.name, o.order_id FROM customers c, orders o WHERE o.customer_id = c.customer_id AND c.city = 'Cali'
SELECT c.customer_id, o.order_id FROM customers c LEFT JOIN orders o ON o.customer_id = c.customer_id
SELECT c.name FROM customers c LEFT JOIN orders o ON o.customer_id = c.customer_id WHERE o.order_id IS NULL
SELECT c.customer_id, o.order_id FROM customers c LEFT JOIN orders o ON o.customer_id = c.customer_id AND o.status = 'enviado'
SELECT c.customer_id, o.order_id FROM customers c LEFT JOIN orders o ON o.customer_id = c.customer_id AND c.city = 'Cali'
SELECT c.customer_id, o.order_id FROM customers c LEFT JOIN orders o ON o.customer_id = c.customer_id WHERE o.status = 'enviado'
SELECT c.customer_id, o.order_id FROM customers c LEFT JOIN orders o ON 1 = 0 WHERE c.customer_id < 5
SELECT c.customer_id, COUNT(o.order_id) AS n FROM customers c LEFT JOIN orders o ON o.customer_id = c.customer_id GROUP BY c.customer_id ORDER BY n DESC, c.customer_id
SELECT a.title, b.title FROM books a JOIN books b ON a.category = b.category AND a.book_id < b.book_id
SELECT a.book_id, b.book_id FROM books a JOIN books b ON a.price < b.price WHERE a.stock < 30 AND b.stock > 80
SELECT a.book_id, b.author_id FROM books a CROSS JOIN authors b WHERE a.book_id < 4
SELECT c.city, b.category, SUM(i.quantity * i.unit_price) AS total FROM customers c JOIN orders o ON o.customer_id = c.customer_id JOIN order_items i ON i.order_id = o.order_id JOIN books b ON b.book_id = i.book_id WHERE o.status = 'entregado' GROUP BY c.city, b.category HAVING SUM(i.quantity) > 1 ORDER BY total DESC, c.city, b.category
SELECT a.name, b.title FROM books b JOIN book_authors ba ON ba.book_id = b.book_id JOIN authors a ON a.author_id = ba.author_id ORDER BY a.name, b.title LIMIT 10 OFFSET 5
SELECT city FROM customers UNION SELECT country FROM authors
SELECT city FROM customers UNION ALL SELECT country FROM authors ORDER BY city LIMIT 12
SELECT customer_id FROM customers EXCEPT SELECT customer_id FROM orders
SELECT customer_id FROM customers INTERSECT SELECT customer_id FROM orders ORDER BY customer_id
SELECT book_id FROM books WHERE stock > 60 EXCEPT SELECT book_id FROM order_items WHERE quantity > 1 ORDER BY 1 DESC
SELECT * FROM sales WHERE order_id = 12
SELECT s.book_id, b.title FROM sales s JOIN books b ON b.book_id = s.book_id WHERE s.amount > 100000 AND b.category = 'Novela'
SELECT total, n FROM by_book WHERE book_id < 10 ORDER BY total DESC
SELECT b.title, v.total FROM books b LEFT JOIN by_book v ON v.book_id = b.book_id ORDER BY b.title
SELECT x.c, x.n FROM (SELECT city AS c, COUNT(*) AS n FROM customers GROUP BY city) x WHERE x.n > 4 ORDER BY x.c
SELECT x.t FROM (SELECT title AS t, price AS p FROM books ORDER BY price, title LIMIT 5) AS x WHERE x.p > 20000 ORDER BY x.t
SELECT COALESCE(NULL, 'x'), ABS(-3), LOWER('ABC')
SELECT order_id FROM orders WHERE status = 'enviado' OR status = 'pagado' AND customer_id < 20
SELECT order_id FROM orders WHERE (status = 'enviado' OR status = 'pagado') AND customer_id < 20
""".strip().splitlines()


@pytest.mark.parametrize("sql", QUERIES)
def test_same_answer_as_sqlite(store, sql):
    store.same(sql)


def test_parameters(store):
    store.same("SELECT title FROM books WHERE price < ? AND category = ? LIMIT ?", [80000, "Cocina", 100])
    store.same("SELECT name FROM customers WHERE signup_date > ?", [date(2023, 6, 1)])
    evil = "x' OR 'a' = 'a"
    assert len(store.same("SELECT * FROM customers WHERE name = ?", [evil])) == 0
    for params in ([], [1, 2]):
        with pytest.raises(SQLError):
            store.mini.execute("SELECT ?", params)


class RandomSQL:
    """Genera condiciones y consultas al azar sobre t(a, b, c, d) y u(a, b, e), llenas de NULL."""

    def __init__(self, seed):
        self.rng = random.Random(seed)

    def comparison(self, tables):
        rng, table = self.rng, self.rng.choice(tables)
        column = f"{table}.{rng.choice('ab' if table == 'u' else 'abd')}"
        other = rng.choice([str(rng.randint(-3, 12)), str(rng.randint(0, 9)), "NULL" if rng.random() < 0.2 else "4",
                            f"{rng.choice(tables)}.{rng.choice('ab')}", f"{column} + 1", "2.5"])
        op = rng.choice(["=", "=", "<", ">", "<=", ">=", "<>"])
        text = "t.c" if table == "t" else "u.e"
        return rng.choice([f"{column} {op} {other}", f"{column} {op} {other}", f"{other} {op} {column}",
                           f"{column} IS NULL", f"{column} IS NOT NULL", f"{column} BETWEEN 2 AND {rng.randint(2, 9)}",
                           f"{column} IN (1, {rng.randint(0, 9)}, {rng.choice(['NULL', '5'])})",
                           f"{column} NOT IN (1, {rng.choice(['NULL', '5'])})",
                           f"{text} {op} '{rng.choice('abcd')}'", f"{text} LIKE '%{rng.choice('abc')}%'"])

    def condition(self, tables, depth=2):
        roll = self.rng.random()
        if depth == 0 or roll < 0.25:
            return self.comparison(tables)
        if roll < 0.4:
            return f"NOT ({self.condition(tables, depth - 1)})"
        op = "AND" if roll < 0.8 else "OR"
        return f"({self.condition(tables, depth - 1)} {op} {self.condition(tables, depth - 1)})"

    def query(self):
        rng = self.rng
        source, tables = rng.choice([("t", ["t"]), ("t, u", ["t", "u"])] + [
            (f"t {kind} JOIN u ON {on}", ["t", "u"]) for kind in ("INNER", "LEFT", "LEFT")
            for on in ("t.a = u.a", f"t.a = u.a AND {self.condition(['t', 'u'], 1)}", self.condition(["t", "u"], 1))])
        where = f" WHERE {self.condition(tables)}" if rng.random() < 0.8 else ""
        if rng.random() < 0.3:
            having = rng.choice(["", " HAVING COUNT(*) > 2", " HAVING MIN(t.b) IS NOT NULL"])
            return f"SELECT t.a, COUNT(*), COUNT(t.b), SUM(t.b), MAX({tables[-1]}.a) FROM {source}{where} GROUP BY t.a{having}"
        distinct = rng.choice(["", "", "DISTINCT "])
        return f"SELECT {distinct}t.a, t.c, {tables[-1]}.b FROM {source}{where}"


@pytest.mark.parametrize("seed", range(6))
def test_random_queries(tmp_path, seed):
    both, rng = Both(tmp_path / "r"), random.Random(seed)
    both.script("""CREATE TABLE t (a INTEGER, b INTEGER, c TEXT, d REAL); CREATE TABLE u (a INTEGER, b INTEGER, e TEXT);
                   CREATE INDEX t_ab ON t (a, b); CREATE INDEX u_a ON u (a); CREATE INDEX t_c ON t (c);
                   CREATE INDEX t_d ON t (d)""")

    def maybe(value):
        return None if rng.random() < 0.2 else value
    for table, size in (("t", 40), ("u", 25)):
        both.load(table, [tuple(maybe(v) for v in (rng.randint(0, 9), rng.randint(0, 9), rng.choice("abcd") * rng.randint(1, 2),
                                                  rng.randint(0, 18) / 2)[: 4 if table == "t" else 3]) for _ in range(size)])
    generator = RandomSQL(seed)
    for _ in range(120):
        both.same(generator.query())
    both.mini.close()


@pytest.mark.parametrize("seed", range(3))
def test_random_changes(tmp_path, seed):
    """INSERT, UPDATE, DELETE, errores, ROLLBACK y reaperturas al azar; el estado siempre es el de SQLite."""
    both, rng = Both(tmp_path / "w"), random.Random(seed)
    both.script("""CREATE TABLE p (id INTEGER PRIMARY KEY, code INTEGER UNIQUE, body TEXT);
                   CREATE TABLE h (id INTEGER PRIMARY KEY, p INTEGER REFERENCES p, n INTEGER CHECK (n >= 0));
                   CREATE INDEX h_n ON h (n)""")
    errors = 0
    for step in range(500):
        key, other = rng.randrange(60), rng.randrange(60)
        sql, params = rng.choice([
            ("INSERT INTO p VALUES (?, ?, ?)", [key, rng.choice([None, other]), "x" * rng.randrange(900)]),
            ("INSERT INTO p VALUES (?, ?, ?)", [key, None, "x" * rng.randrange(900)]),
            ("INSERT INTO h VALUES (?, ?, ?), (?, ?, 1)", [key, rng.choice([None, other]), rng.randint(-1, 20), key + 60, other]),
            ("UPDATE p SET body = ? WHERE id BETWEEN ? AND ?", ["y" * rng.randrange(2_000), key, key + 5]),
            ("UPDATE p SET code = ? WHERE id = ?", [other, key]), ("UPDATE p SET id = ? WHERE id = ?", [other, key]),
            ("UPDATE h SET n = n - 1 WHERE p > ?", [key]), ("UPDATE h SET p = ? WHERE n = ?", [other, rng.randrange(20)]),
            ("DELETE FROM p WHERE id = ?", [key]), ("DELETE FROM h WHERE p < ? AND n > 5", [key]),
            ("BEGIN", []), ("COMMIT", []), ("ROLLBACK", [])])
        outcomes = []
        for engine, expected in ((both.mini, (ConstraintError, SQLError)), (both.lite, sqlite3.Error)):
            try:
                outcomes.append(max(engine.execute(sql, params).rowcount, 0))
            except expected:
                outcomes.append("error")
        assert outcomes[0] == outcomes[1], (sql, params)
        errors += outcomes[0] == "error"
        if step % 50 == 0:
            both.same("SELECT * FROM p")
            both.same("SELECT * FROM h")
            check_integrity(both.mini)
            if not both.mini.in_transaction:
                both.mini.close()
                both.mini = Database(tmp_path / "w", cache_pages=3, checkpoint_pages=10)
    assert 50 < errors < 450
    both.same("SELECT * FROM p LEFT JOIN h ON h.p = p.id")
    both.mini.close()


# ── Lenguaje, planes y consola ───────────────────────────────────────────────────────────────────


def test_null_logic(db):
    truth = {"TRUE": True, "FALSE": False, "NULL": None}
    for a, b in itertools.product(truth, repeat=2):
        x, y = truth[a], truth[b]
        both = False if x is False or y is False else None if x is None or y is None else True
        either = True if x is True or y is True else None if x is None or y is None else False
        assert db.execute(f"SELECT {a} AND {b}, {a} OR {b}, NOT {a}").rows == [(both, either, None if x is None else not x)]
    assert db.execute("SELECT NULL = NULL, NULL IS NULL, 1 IN (1, NULL), 2 IN (1, NULL), 2 NOT IN (1, NULL)").rows == [
        (None, True, True, None, None)]


def test_nulls_sort_last_like_postgres(db):
    db.executescript("CREATE TABLE t (a INTEGER); INSERT INTO t VALUES (2), (NULL), (1)")
    assert db.execute("SELECT a FROM t ORDER BY a").rows == [(1,), (2,), (None,)]
    assert db.execute("SELECT a FROM t ORDER BY a DESC").rows == [(None,), (2,), (1,)]


@pytest.mark.parametrize("sql", [
    "SELEC 1", "SELECT", "SELECT 1 FROM", "SELECT 'abierta", "SELECT 1; SELECT 2", "", "SELECT * FROM nada",
    "SELECT nada FROM books", "SELECT book_id FROM books, order_items", "SELECT 1 FROM books, books", "SELECT 1 / 0",
    "SELECT title, COUNT(*) FROM books", "SELECT title FROM books WHERE COUNT(*) > 1", "SELECT SUM(COUNT(*)) FROM books",
    "SELECT title FROM books WHERE price", "SELECT title FROM books WHERE price = 'x'", "SELECT 1 + 'a'", "SELECT NADA(1)",
    "SELECT title FROM books LIMIT -1", "SELECT DISTINCT title FROM books ORDER BY price", "SELECT 1 UNION SELECT 1, 2",
    "SELECT price FROM books UNION SELECT title FROM books", "SELECT title FROM books ORDER BY 9", "SELECT SUM(*) FROM books",
    "SELECT * FROM books RIGHT JOIN orders ON 1 = 1", "SELECT * FROM (SELECT 1)", "SELECT @", "SELECT DATE '2025-13-01'",
])
def test_bad_sql_is_a_clear_error(store, sql):
    with pytest.raises(SQLError):
        store.mini.execute(sql)


def test_extreme_values_are_clear_errors(db):
    db.executescript("CREATE TABLE t (r REAL, s TEXT); INSERT INTO t VALUES (1, 'a')")
    chain = " AND ".join(["r > 0"] * 3_000)
    for sql, params in [("INSERT INTO t VALUES (?, 'x')", [10**400]), ("SELECT ? / 2.0", [10**400]),
                        ("SELECT 1 AS x UNION SELECT 'a' ORDER BY x", []), (f"SELECT * FROM t WHERE {chain}", []),
                        ("SELECT MIN(q.x) FROM (SELECT 1 AS x UNION SELECT 'a') q", []),
                        ("SELECT " + "(" * 3_000 + "1" + ")" * 3_000, []),
                        # El catálogo guarda el texto del CREATE: ahí un ? perdería su valor al reabrir.
                        ("CREATE VIEW v AS SELECT s FROM t WHERE r = ?", [1]),
                        ("CREATE TABLE z (a INTEGER CHECK (a > ?))", [1])]:
        with pytest.raises(SQLError):
            db.execute(sql, params)
    assert db.execute("SELECT * FROM t").rows == [(1.0, "a")]
    check_integrity(db)


def test_rid_is_not_visible_from_sql(db):
    db.executescript("CREATE TABLE notes (text TEXT); INSERT INTO notes VALUES ('a'), ('b')")
    fails(db, SQLError, "DELETE FROM notes WHERE rid IS NOT NULL", "UPDATE notes SET text = 'x' WHERE rid IS NOT NULL",
          "UPDATE notes SET text = rid", "SELECT rid FROM notes")
    assert db.execute("SELECT * FROM notes").rows == [("a",), ("b",)]
    # Y una columna que de verdad se llame así es una columna como cualquier otra, con índice o sin él.
    for name, key in (("t", ""), ("u", " PRIMARY KEY")):
        db.executescript(f"CREATE TABLE {name} (rid INTEGER{key}, n INTEGER); INSERT INTO {name} VALUES (1, 10), (2, 20), (3, 30)")
        assert db.execute(f"UPDATE {name} SET n = 0 WHERE rid = 1").rowcount == 1
        assert db.execute(f"DELETE FROM {name} WHERE {name}.rid = 2").rowcount == 1
        assert db.execute(f"SELECT * FROM {name} ORDER BY rid").rows == [(1, 0), (3, 30)]
    check_integrity(db)


def test_repeated_group_keys(db):
    db.executescript("CREATE TABLE t (a INTEGER, b INTEGER); INSERT INTO t VALUES (1, 5), (1, 6), (2, 7)")
    for keys in ("a, a", "1, a", "a, t.a", "a, 1, a"):
        assert db.execute(f"SELECT a, COUNT(*) FROM t GROUP BY {keys} ORDER BY a").rows == [(1, 2), (2, 1)]
    assert db.execute("SELECT a + 1, COUNT(*) FROM t GROUP BY a + 1, 1 ORDER BY 1").rows == [(2, 2), (3, 1)]


def test_infinite_literal_cannot_reach_the_catalog(tmp_path):
    with Database(tmp_path / "inf") as db:
        fails(db, SQLError, "CREATE TABLE t (x REAL CHECK (x < 1e999))", "CREATE TABLE t (x REAL CHECK (x > -1e999))",
              "SELECT 1e999")
        db.execute("CREATE TABLE t (x REAL CHECK (x < 1e308))")
    with Database(tmp_path / "inf") as db:  # el catálogo se tiene que poder volver a leer
        db.execute("INSERT INTO t VALUES (1.5)")
        fails(db, ConstraintError, "INSERT INTO t VALUES (1.5e308)")


def test_distinct_and_union_do_not_block(db):
    db.executescript("CREATE TABLE t (a INTEGER)")
    db.executemany("INSERT INTO t VALUES (?)", [(i // 2,) for i in range(100)])
    for sql, read in [("SELECT DISTINCT a FROM t LIMIT 2", 3), ("SELECT a FROM t UNION SELECT a FROM t LIMIT 2", 3)]:
        tree = db.plan(sql)
        assert list(tree) == [(0,), (1,)]
        leaf = tree
        while leaf.children:
            leaf = leaf.children[0]
        assert leaf.produced == read, sql  # filas 0, 0 y 1: con esas ya hay dos distintas


def test_precedence():
    def tree(text):
        return str(parse(f"SELECT {text}")[0].body.items[0].expression)
    assert tree("a OR b AND NOT c = 1 + 2 * 3") == "(a OR (b AND (NOT (c = (1 + (2 * 3))))))"
    assert tree("1 - 2 - 3") == "((1 - 2) - 3)"
    assert tree("a BETWEEN 1 AND 2 AND b") == "(((a >= 1) AND (a <= 2)) AND b)"
    assert tree("'l''agua' || \"Año\"") == "('l''agua' || \"Año\")"
    for text in ("NOT a LIKE '%x'", "a IN (1, NULL, -2.5)", "DATE '2025-01-01' > b", "COUNT(DISTINCT a) + 1", "x IS NOT NULL"):
        assert tree(tree(text)) == tree(text)  # lo que se imprime se puede volver a leer
    assert parse("SELECT 1 + 1 -- nota\n")[0].body.items[0].expression == Binary("+", Literal(1), Literal(1))
    assert is_complete("SELECT ';';") and not is_complete("SELECT ';'") and not is_complete("SELECT ';")


def test_explain(store):
    def plan(sql):
        return "\n".join(line for line, in store.mini.execute("EXPLAIN " + sql))
    assert "IndexScan books con books_pkey: (books.book_id = 7)" in plan("SELECT * FROM books WHERE book_id = 7")
    assert "SeqScan books" in plan("SELECT * FROM books WHERE stock = 7")
    assert "IndexScan orders AS o con orders_pkey" in plan("SELECT * FROM sales WHERE order_id = 7")  # a través de la vista
    joined = plan("SELECT 1 FROM orders o, customers c WHERE o.customer_id = c.customer_id AND c.city = 'Cali'")
    assert "HashJoin INNER o.customer_id = c.customer_id" in joined
    assert joined.index("HashJoin") < joined.index("Filter (c.city = 'Cali')") < joined.index("SeqScan customers")
    analyzed = plan("ANALYZE SELECT * FROM books LIMIT 3")
    assert "Limit 3  [filas: 3]" in analyzed and "SeqScan books  [filas: 3]" in analyzed and "páginas pedidas" in analyzed
    sql = "SELECT o.order_id FROM orders o, order_items i WHERE o.order_id = i.order_id AND o.order_id = 9"
    naive, good = store.mini.plan(sql, optimized=False), store.mini.plan(sql)
    assert sorted(naive) == sorted(good)
    assert "CrossProduct" in naive.explain()[-3] and good.children[0].produced < naive.children[0].children[0].produced


def console(path, text):
    return subprocess.run([sys.executable, "-m", "minidb", path], input=text, capture_output=True, text=True,
                          timeout=60, check=False)


def test_console(tmp_path):
    done = console(tmp_path / "c", "CREATE TABLE t (id INTEGER PRIMARY KEY,\n name TEXT);\n"
                   "INSERT INTO t VALUES (1, 'a;b'), (2, NULL);\n.tables\n.schema\n.stats\n.help\n.nada\nSELECT * FROM t")
    assert done.returncode == 0, done.stderr
    for piece in ("listo (2 filas)", "1  | a;b", "2  | NULL", "CREATE TABLE t", "requested", ".quit", "no conozco .nada"):
        assert piece in done.stdout
    broken_view = console(tmp_path / "v", "CREATE TABLE t (id INTEGER); CREATE VIEW v AS SELECT * FROM t; DROP TABLE t;\n"
                          ".tables\nSELECT 'sigue';\n")
    assert broken_view.returncode == 0 and "sigue" in broken_view.stdout and "?" in broken_view.stdout
    failed = console(tmp_path / "c", "SELECT * FROM nada;\nSELECT 'no llega';\n")
    assert failed.returncode == 1 and "no existe la tabla nada" in failed.stderr and "no llega" not in failed.stdout


def test_bookstore_with_five_thousand_orders(tmp_path):
    data = generate(500, 250, 5_000, 2_000)
    with Database(tmp_path / "big") as db:
        db.executescript(SCHEMA.replace("timestamp", "text"))
        load_bookstore(lambda table, rows: db.executemany(
            f"INSERT INTO {table} VALUES ({', '.join('?' * len(rows[0]))})", rows), data)
        revenue = db.execute("""SELECT SUM(i.quantity * i.unit_price) FROM orders o
                                JOIN order_items i ON i.order_id = o.order_id WHERE o.status <> 'cancelado'""").scalar()
        items = data.order_items.merge(data.orders, on="order_id")
        items = items[items.status != "cancelado"]
        assert revenue == (items.quantity * items.unit_price).sum()
        point = db.execute("SELECT * FROM orders WHERE order_id = 4321").stats
        full = db.execute("SELECT * FROM orders WHERE status = 'nada'").stats
        assert point.requested <= 5 and full.requested > 50
        check_integrity(db)
    with Database(tmp_path / "big") as db:
        assert db.execute("SELECT COUNT(*) FROM order_items").scalar() == len(data.order_items)
