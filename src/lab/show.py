"""Formato de salida de los notebooks."""

import json
import time
from contextlib import contextmanager

import pandas as pd

# Un color fijo por familia en toda la serie
COLORS = {
    "relational": "#2f5d8a",
    "document": "#4f8a4c",
    "keyvalue": "#b5483a",
    "wide": "#7a5aa6",
    "graph": "#c98a1b",
    "analytic": "#1f8a8a",
    "gray": "#8a8a8a",
}


def style():
    """Estilo común de las figuras. Se llama una vez al comienzo de cada notebook."""
    import matplotlib.pyplot as plt

    plt.rcParams.update({
        "figure.dpi": 110, "axes.grid": True, "grid.alpha": 0.3, "axes.axisbelow": True,
        "axes.spines.top": False, "axes.spines.right": False,
        "axes.prop_cycle": plt.cycler(color=list(COLORS.values())),
    })


def sql(conn, query, params=None):
    """Corre una consulta en PostgreSQL o DuckDB y devuelve un DataFrame."""
    cur = conn.execute(query, params) if params is not None else conn.execute(query)
    if cur.description is None:
        return pd.DataFrame()
    return pd.DataFrame(cur.fetchall(), columns=[c[0] for c in cur.description])


def explain(conn, query, params=None, analyze=True):
    """Imprime el plan de ejecución de PostgreSQL."""
    options = "ANALYZE, BUFFERS" if analyze else "COSTS"
    for (line,) in conn.execute(f"EXPLAIN ({options}) {query}", params).fetchall():
        print(line)


def show(value):
    """Imprime documentos (dict o lista) como JSON legible."""
    print(json.dumps(value, indent=2, ensure_ascii=False, default=str))


def expect_error(action, *args, **kwargs):
    """Corre algo que DEBE fallar e imprime el error en una línea."""
    try:
        action(*args, **kwargs)
    except Exception as error:  # noqa: BLE001
        print(f"✗ {type(error).__name__}: {str(error).splitlines()[0]}")
        return error
    raise AssertionError("se esperaba un error y no ocurrió")


@contextmanager
def timer(label):
    """with timer("con índice") as t: …   →   t.ms queda con los milisegundos."""
    class Result:
        ms = 0.0
    result, start = Result(), time.perf_counter()
    yield result
    result.ms = (time.perf_counter() - start) * 1000
    print(f"{label}: {result.ms:,.1f} ms")


def best_ms(action, repeat=5):
    """Milisegundos de la mejor de varias corridas: la menos afectada por el ruido."""
    times = []
    for _ in range(repeat):
        start = time.perf_counter()
        action()
        times.append((time.perf_counter() - start) * 1000)
    return min(times)
