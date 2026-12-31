"""Ejecuta los notebooks de principio a fin y guarda sus salidas.

    python scripts/run_notebooks.py            # todos
    python scripts/run_notebooks.py 07 13      # solo los que empiezan por esos números
    python scripts/run_notebooks.py --dry 07   # ejecuta sin guardar
"""

import sys
import time
from pathlib import Path

import nbformat
from nbclient import NotebookClient
from nbclient.exceptions import CellExecutionError

ROOT = Path(__file__).resolve().parent.parent
flags = {a for a in sys.argv[1:] if a.startswith("--")}
wanted = tuple(a for a in sys.argv[1:] if not a.startswith("--"))
paths = [p for p in sorted(ROOT.glob("notebooks/*/*.ipynb")) if not wanted or p.name.startswith(wanted)]
if not paths:
    sys.exit("Ningún notebook coincide.")

failed = []
for path in paths:
    notebook = nbformat.read(path, as_version=4)
    start = time.perf_counter()
    try:
        NotebookClient(notebook, timeout=600, kernel_name="python3",
                       resources={"metadata": {"path": str(path.parent)}}).execute()
        status = "ok"
    except CellExecutionError as error:
        status = "FALLA"
        failed.append((path.name, str(error)[-1500:]))
    if status == "ok" and "--dry" not in flags:
        for cell in notebook.cells:
            cell.metadata.pop("execution", None)  # marcas de hora: ensucian el diff
        nbformat.write(notebook, path)
    print(f"{status:5} {time.perf_counter() - start:6.1f} s  {path.relative_to(ROOT)}", flush=True)

for name, error in failed:
    print(f"\n──── {name}\n{error}")
sys.exit(bool(failed))
