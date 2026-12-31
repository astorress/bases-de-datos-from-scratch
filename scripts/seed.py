"""Carga la librería en el esquema public de PostgreSQL para explorarla con `make psql`."""

from lab.clients import postgres
from lab.dataset import load_postgres

conn = postgres(schema="public")
store = load_postgres(conn)
for name, frame in store.tables().items():
    print(f"{name:14} {len(frame):>7,} filas")
