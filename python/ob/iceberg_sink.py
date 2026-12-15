"""Iceberg sink (P1, `lakehouse` extra): tables in a SQLite-backed catalog.

Data files are Parquet written by parquet_sink, so the table content is the
same as the Parquet sink's. The digest is taken over the rows read back from
the table, not over Iceberg metadata: snapshot metadata carries wall-clock
timestamps and UUID file names, so its bytes are not reproducible. What D5
pins here is the content, and the content is checked the same way for every
sink.

pyiceberg and pyarrow are imported lazily; the default pipeline never loads them.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from . import canonical, parquet_sink
from .parsers import TransformError

NAMESPACE = "openib"


def open_catalog(data_root: Path):
    try:
        from pyiceberg.catalog.sql import SqlCatalog
    except ImportError:
        raise TransformError(
            "the Iceberg sink needs the lakehouse extra; run with PY=path/to/an/env "
            "that has it installed, e.g. make rebuild PY=.venv-lake/bin/python"
        ) from None

    root = (data_root / "lakehouse").resolve()
    root.mkdir(parents=True, exist_ok=True)
    catalog = SqlCatalog(
        "openib",
        uri=f"sqlite:///{root / 'catalog.db'}",
        warehouse=(root / "iceberg").as_uri(),
    )
    catalog.create_namespace_if_not_exists(NAMESPACE)
    return catalog


def _digest(rows: list[dict], sort_keys: list[str]) -> str:
    ordered = sorted(rows, key=lambda r: canonical.sort_key(r, sort_keys))
    lines = [canonical.dumps(row) for row in ordered]
    return canonical.sha256_bytes(("\n".join(lines) + "\n").encode("utf-8"))


def write_table(
    catalog, name: str, records: Iterable[Mapping[str, Any]], sort_keys: list[str]
) -> str:
    """Replace one Iceberg table's contents and prove the round trip.

    The expected digest is taken over the all-text form of the input rows, which
    is exactly what the table stores. The actual digest is taken over what the
    table reads back. They must match, or the write is refused: a lakehouse that
    silently changed a value would otherwise be trusted by every later run.
    """
    records = list(records)
    arrow = parquet_sink.to_arrow(records, sort_keys)
    columns = arrow.column_names
    text_rows = [
        {column: parquet_sink.cell_text(row.get(column)) for column in columns}
        for row in records
    ]
    expected = _digest(text_rows, sort_keys)

    table = catalog.create_table_if_not_exists(f"{NAMESPACE}.{name}", schema=arrow.schema)
    if table.current_snapshot() is None:
        table.append(arrow)
    else:
        table.overwrite(arrow)
    back = table.scan().to_arrow().to_pylist()
    actual = _digest(back, sort_keys)
    if actual != expected:
        raise RuntimeError(f"{name}: lakehouse round trip changed the content")
    return actual


def prune(catalog, keep: set[str]) -> list[str]:
    """Drop tables this run did not write, so the lakehouse matches the warehouse."""
    dropped = []
    for identifier in catalog.list_tables(NAMESPACE):
        name = identifier[-1]
        if name not in keep:
            catalog.drop_table(f"{NAMESPACE}.{name}")
            dropped.append(name)
    return dropped
