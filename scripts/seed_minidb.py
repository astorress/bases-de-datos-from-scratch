"""Crea la librería (en tamaño reducido) dentro de minidb, para explorarla con `make minidb`."""

import sys
from pathlib import Path

from lab.dataset import SCHEMA, generate
from minidb import Database

path = Path(sys.argv[1])
if path.exists():
    sys.exit()
path.parent.mkdir(parents=True, exist_ok=True)
partial = path.with_name(path.name + ".tmp")
for leftover in path.parent.glob(partial.name + "*"):
    leftover.unlink()

store = generate(customers=500, books=250, orders=5_000, events=2_000)
with Database(partial) as db:
    db.executescript(SCHEMA.replace("timestamp", "text"))  # minidb no tiene TIMESTAMP: va como texto
    for name, frame in store.tables().items():
        rows = [[str(v) if c in ("ordered_at", "happened_at") else v for c, v in r.items()] for r in store.records(name)]
        db.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(frame.columns))})", rows)
partial.rename(path)  # solo aparece con su nombre definitivo si se cargó completa
partial.with_name(partial.name + ".wal").unlink(missing_ok=True)  # quedó vacío al cerrar
