# Warehouse

The warehouse is built by `ob run` in one of three containers, chosen with
`--sink`:

| Sink | Container | Status |
|---|---|---|
| `jsonl` (default) | canonical JSONL, zero dependencies | live |
| `parquet` | Parquet, fixed row groups, pinned pyarrow | live (`lakehouse` extra) |
| `iceberg` | Iceberg tables in a SQLite catalog under `data/lakehouse/` | live (`lakehouse` extra) |

Table names are `<layer>.<table>`, for example `objects.issuer` or
`silver.financial_fact`. Iceberg tables are named `<layer>_<table>` in the
`openib` namespace. The layers are bronze, silver, objects and links, as laid
out in `ob/warehouse.py`.

Still planned, not written:

- **Ontology-generated DDL.** Iceberg tables are created from the Arrow schema
  of each run today. Typed DDL emitted from `ontology/v1.toml` is P2 codegen.
- **Partitioning and clustering.** Not yet applied; tables are single-partition.

Owner: Data Platform Engineer.
