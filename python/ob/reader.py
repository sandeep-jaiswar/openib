"""Read warehouse tables from whichever sink the latest run wrote.

The warehouse is the output of the most recent run, so every reader asks the
run receipts which container that was, then loads the table from it. Both the
CLI and the serving API go through here, so they cannot disagree.

Tables are cached per process and keyed on the latest receipt's identity, so a
new run invalidates the cache without any explicit signal.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from . import canonical, parquet_sink

_lock = threading.Lock()
_cache: dict[tuple, list[dict]] = {}
_cache_token: tuple | None = None


def latest_run(data_root: Path) -> Path | None:
    runs = list((data_root / "runs").glob("*.json"))
    if not runs:
        return None
    return max(runs, key=lambda p: (p.stat().st_mtime_ns, p.name))


def latest_sink(data_root: Path) -> str:
    """The container the most recent run wrote."""
    run = latest_run(data_root)
    if run is None:
        return "jsonl"
    return json.loads(run.read_text(encoding="utf-8")).get("sink", "jsonl")


def _token(data_root: Path) -> tuple:
    run = latest_run(data_root)
    if run is None:
        return ("empty",)
    return (str(run), run.stat().st_mtime_ns)


def _load_uncached(data_root: Path, sink: str, layer: str, name: str) -> list[dict]:
    if sink == "iceberg":
        from pyiceberg.exceptions import NoSuchTableError

        from . import iceberg_sink

        catalog = iceberg_sink.open_catalog(data_root)
        try:
            table = catalog.load_table(f"{iceberg_sink.NAMESPACE}.{layer}_{name}")
        except NoSuchTableError:
            return []
        return table.scan().to_arrow().to_pylist()
    stem = data_root / "warehouse" / layer / name
    if sink == "parquet":
        return parquet_sink.read_table(stem.with_suffix(".parquet"))
    return canonical.read_table(stem.with_suffix(".jsonl"))


def load(data_root: Path, layer: str, name: str) -> list[dict]:
    """One warehouse table, as rows of text cells. Missing tables read as empty."""
    global _cache_token
    with _lock:
        token = _token(data_root)
        if token != _cache_token:
            _cache.clear()
            _cache_token = token
        key = (layer, name)
        if key not in _cache:
            _cache[key] = _load_uncached(data_root, latest_sink(data_root), layer, name)
        return _cache[key]


def clear_cache() -> None:
    global _cache_token
    with _lock:
        _cache.clear()
        _cache_token = None


def index(data_root: Path, layer: str, name: str, field: str) -> dict[str, list[dict]]:
    """Rows of one table grouped by one field. Built once per warehouse version.

    Without this every request scans the whole table; with it a lookup touches
    only the rows it returns. Cached with the table, so a new run rebuilds it.
    """
    rows = load(data_root, layer, name)
    key = ("index", layer, name, field)
    with _lock:
        if key not in _cache:
            grouped: dict[str, list[dict]] = {}
            for row in rows:
                grouped.setdefault(row[field], []).append(row)
            _cache[key] = grouped  # type: ignore[assignment]
        return _cache[key]  # type: ignore[return-value]
