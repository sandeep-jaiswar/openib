"""Parquet sink (P1, `lakehouse` extra).

Same rows, same total sort order and the same hash contract as the JSONL sink
(D5). Only the container differs, so swapping sinks is a sink change and not a
determinism change (docs/adr/0006-jsonl-sink-before-parquet.md).

pyarrow is imported lazily so the default pipeline stays zero-dependency.

Every cell is written as its exact canonical text, so no decimal is ever stored
in a binary float. Typed Iceberg columns come with the P2 ontology codegen; until
then the Parquet schema is all strings, and that is deliberate.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any

from . import canonical

# Fixed, so the same rows always cut into the same row groups.
ROW_GROUP_ROWS = 65_536


def cell_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def pyarrow_version() -> str:
    import pyarrow

    return pyarrow.__version__


def to_arrow(records: Iterable[Mapping[str, Any]], sort_keys: list[str]):
    """Rows as a sorted Arrow table of string columns. Shared by every lakehouse sink."""
    import pyarrow as pa

    rows = sorted(records, key=lambda r: canonical.sort_key(r, sort_keys))
    columns = sorted({key for row in rows for key in row})
    return pa.table(
        {
            column: pa.array([cell_text(row.get(column)) for row in rows], type=pa.string())
            for column in columns
        }
    )


def write_table(path: Path, records: Iterable[Mapping[str, Any]], sort_keys: list[str]) -> str:
    """Write a sorted, deterministic Parquet table. Returns its SHA-256."""
    import pyarrow.parquet as pq

    table = to_arrow(records, sort_keys)
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        table,
        path,
        row_group_size=ROW_GROUP_ROWS,
        compression="zstd",
        use_dictionary=True,
        write_statistics=True,
        version="2.6",
        data_page_version="1.0",
    )
    return canonical.sha256_file(path)


def read_table(path: Path) -> list[dict]:
    import pyarrow.parquet as pq

    if not path.exists():
        return []
    return pq.read_table(path).to_pylist()
