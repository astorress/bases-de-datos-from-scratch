"""La Librería Macondo: una librería en línea inventada que usan todos los notebooks.

Los datos son sintéticos y siempre salen iguales (misma semilla). Las tablas:

    customers(customer_id, name, email, city, signup_date)
    authors(author_id, name, country)
    books(book_id, isbn, title, category, price, stock)
    book_authors(book_id, author_id)                      -- muchos a muchos
    orders(order_id, customer_id, ordered_at, status)
    order_items(order_id, book_id, quantity, unit_price)
    events(event_id, customer_id, book_id, kind, happened_at)   -- navegación web

Los precios van en pesos colombianos, sin decimales.
"""

from dataclasses import dataclass, fields

import numpy as np
import pandas as pd

SEED = 1970  # el año del artículo de Codd

CITIES = ["Bogotá", "Medellín", "Cali", "Barranquilla", "Cartagena", "Bucaramanga", "Pereira", "Manizales"]
CITY_P = [0.32, 0.22, 0.14, 0.10, 0.07, 0.06, 0.05, 0.04]
CATEGORIES = ["Novela", "Cuento", "Poesía", "Ciencia", "Historia", "Infantil", "Tecnología", "Cocina"]
COUNTRIES = ["Colombia", "México", "Argentina", "Chile", "Perú", "España"]
FIRST = ["Laura", "Andrés", "Camila", "Juan", "Valentina", "Mateo", "Sofía", "Daniel", "Mariana", "Felipe",
         "Natalia", "Santiago", "Paula", "Julián", "Gabriela", "Tomás", "Lucía", "Nicolás", "Elena", "David"]
LAST = ["Gómez", "Rodríguez", "Martínez", "López", "Ramírez", "Torres", "Díaz", "Vargas", "Castro", "Rojas",
        "Moreno", "Ortiz", "Suárez", "Mejía", "Cárdenas", "Pineda", "Quintero", "Salazar", "Arango", "Zapata"]
THING = ["El río", "La casa", "El mapa", "La lluvia", "El jardín", "La memoria", "El tren", "La montaña",
         "El faro", "La noche", "El café", "La biblioteca", "El invierno", "La isla", "El reloj", "La ventana"]
OF = ["de los espejos", "del último verano", "sin nombre", "de papel", "de las mareas", "del coronel",
      "de cristal", "de los pájaros", "del olvido", "de medianoche", "de barro", "de los números",
      "del sur", "de sal", "de las preguntas", "del regreso"]


@dataclass
class Bookstore:
    customers: pd.DataFrame
    authors: pd.DataFrame
    books: pd.DataFrame
    book_authors: pd.DataFrame
    orders: pd.DataFrame
    order_items: pd.DataFrame
    events: pd.DataFrame

    def tables(self):
        return {f.name: getattr(self, f.name) for f in fields(self)}

    def records(self, table):
        """Filas de una tabla como diccionarios con tipos de Python (int, str, datetime)."""
        frame = getattr(self, table)
        columns = [frame[c].dt.to_pydatetime() if frame[c].dtype.kind == "M" else frame[c].tolist()
                   for c in frame.columns]
        return [dict(zip(frame.columns, row)) for row in zip(*columns)]


def _isbn13(n):
    digits = f"978958{n:06d}"
    check = (10 - sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(digits)) % 10) % 10
    return digits + str(check)


def _ascii(text):
    return text.lower().translate(str.maketrans("áéíóúñü", "aeiounu"))


def generate(customers=2_000, books=250, orders=20_000, events=60_000, seed=SEED):
    """Genera la librería. Los tamaños se pueden cambiar; con los mismos números sale siempre lo mismo."""
    rng = np.random.default_rng(seed)
    start, days = np.datetime64("2024-01-01T00:00:00"), 730  # 2024 y 2025

    # Clientes
    first, last = rng.choice(FIRST, customers), rng.choice(LAST, customers)
    ids = np.arange(1, customers + 1)
    customers_df = pd.DataFrame({
        "customer_id": ids,
        "name": [f"{a} {b}" for a, b in zip(first, last)],
        "email": [f"{_ascii(a)}.{_ascii(b)}{i}@correo.example" for a, b, i in zip(first, last, ids)],
        "city": rng.choice(CITIES, customers, p=CITY_P),
        "signup_date": (start.astype("datetime64[D]") - rng.integers(0, 365, customers).astype("timedelta64[D]")).astype("datetime64[s]"),
    })

    # Autores y libros; uno de cada cinco libros tiene dos autores
    n_authors = max(2, books // 4)
    pairs = [f"{a} {b}" for a in FIRST for b in LAST]
    authors_df = pd.DataFrame({
        "author_id": np.arange(1, n_authors + 1),
        "name": rng.permutation(pairs)[:n_authors],
        "country": rng.choice(COUNTRIES, n_authors),
    })
    combos = [f"{a} {b}" for a in THING for b in OF]
    titles = rng.permutation(combos)
    book_ids = np.arange(1, books + 1)
    books_df = pd.DataFrame({
        "book_id": book_ids,
        "isbn": [_isbn13(i) for i in book_ids],
        "title": [titles[i % len(titles)] + (f" (vol. {i // len(titles) + 1})" if i >= len(titles) else "")
                  for i in range(books)],
        "category": rng.choice(CATEGORIES, books),
        "price": rng.integers(18, 140, books) * 1_000,
        "stock": rng.integers(0, 120, books),
    })
    links = []
    for book_id in book_ids:
        size = 2 if rng.random() < 0.2 else 1
        links += [(book_id, a) for a in sorted(rng.choice(n_authors, size, replace=False) + 1)]
    book_authors_df = pd.DataFrame(links, columns=["book_id", "author_id"])

    # Popularidad con cola larga: pocos libros y pocos clientes concentran la actividad
    book_p = 1 / np.arange(1, books + 1) ** 0.8
    book_p = rng.permutation(book_p / book_p.sum())
    customer_p = 1 / np.arange(1, customers + 1) ** 0.5
    customer_p = rng.permutation(customer_p / customer_p.sum())

    # Pedidos en orden de fecha, con más ventas en diciembre
    day_p = np.where(pd.DatetimeIndex(start.astype("datetime64[D]") + np.arange(days).astype("timedelta64[D]")).month == 12, 2.2, 1.0)
    offset = rng.choice(days, orders, p=day_p / day_p.sum()) * 86_400 + rng.integers(7 * 3600, 22 * 3600, orders)
    orders_df = pd.DataFrame({
        "order_id": np.arange(1, orders + 1),
        "customer_id": rng.choice(ids, orders, p=customer_p),
        "ordered_at": start + np.sort(offset).astype("timedelta64[s]"),
        "status": rng.choice(["entregado", "enviado", "pagado", "cancelado"], orders, p=[0.82, 0.07, 0.05, 0.06]),
    })

    # De una a cinco líneas por pedido, sin repetir libro dentro del mismo pedido
    lines = np.repeat(orders_df["order_id"].to_numpy(), rng.choice([1, 2, 3, 4, 5], orders,
                                                                  p=[0.42, 0.28, 0.16, 0.09, 0.05]))
    items = pd.DataFrame({"order_id": lines, "book_id": rng.choice(book_ids, len(lines), p=book_p)})
    items = items.drop_duplicates().reset_index(drop=True)
    items["quantity"] = rng.choice([1, 2, 3], len(items), p=[0.85, 0.11, 0.04])
    items["unit_price"] = books_df["price"].to_numpy()[items["book_id"].to_numpy() - 1]

    # Navegación web
    when = rng.integers(0, days * 86_400, events)
    events_df = pd.DataFrame({
        "event_id": np.arange(1, events + 1),
        "customer_id": rng.choice(ids, events, p=customer_p),
        "book_id": rng.choice(book_ids, events, p=book_p),
        "kind": rng.choice(["vista", "carrito", "favorito"], events, p=[0.80, 0.14, 0.06]),
        "happened_at": start + np.sort(when).astype("timedelta64[s]"),
    })
    return Bookstore(customers_df, authors_df, books_df, book_authors_df, orders_df, items, events_df)


SCHEMA = """
CREATE TABLE customers (
    customer_id integer PRIMARY KEY,
    name        text NOT NULL,
    email       text NOT NULL UNIQUE,
    city        text NOT NULL,
    signup_date date NOT NULL
);
CREATE TABLE authors (
    author_id integer PRIMARY KEY,
    name      text NOT NULL,
    country   text NOT NULL
);
CREATE TABLE books (
    book_id  integer PRIMARY KEY,
    isbn     text    NOT NULL UNIQUE,
    title    text    NOT NULL,
    category text    NOT NULL,
    price    integer NOT NULL CHECK (price > 0),
    stock    integer NOT NULL CHECK (stock >= 0)
);
CREATE TABLE book_authors (
    book_id   integer REFERENCES books,
    author_id integer REFERENCES authors,
    PRIMARY KEY (book_id, author_id)
);
CREATE TABLE orders (
    order_id    integer PRIMARY KEY,
    customer_id integer   NOT NULL REFERENCES customers,
    ordered_at  timestamp NOT NULL,
    status      text      NOT NULL CHECK (status IN ('pagado', 'enviado', 'entregado', 'cancelado'))
);
CREATE TABLE order_items (
    order_id   integer REFERENCES orders,
    book_id    integer REFERENCES books,
    quantity   integer NOT NULL CHECK (quantity > 0),
    unit_price integer NOT NULL CHECK (unit_price > 0),
    PRIMARY KEY (order_id, book_id)
);
CREATE TABLE events (
    event_id    integer PRIMARY KEY,
    customer_id integer   NOT NULL REFERENCES customers,
    book_id     integer   NOT NULL REFERENCES books,
    kind        text      NOT NULL,
    happened_at timestamp NOT NULL
);
"""


def load_postgres(conn, store=None):
    """Crea las tablas en el esquema activo de `conn` y las llena con COPY. Devuelve los datos."""
    store = store or generate()
    conn.execute(SCHEMA)
    for name, frame in store.tables().items():
        rows = [tuple(r.values()) for r in store.records(name)]
        with conn.cursor() as cur, cur.copy(f"COPY {name} ({', '.join(frame.columns)}) FROM STDIN") as copy:
            for row in rows:
                copy.write_row(row)
    conn.execute("ANALYZE")
    return store
