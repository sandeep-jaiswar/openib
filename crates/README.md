# Rust crates (P1)

Status: `ob-manifest` has landed. The others are still to do. The pinned
toolchain is in `rust-toolchain.toml`, so no machine needs a manual rustup step.
Run `make crates` for fmt, clippy and tests. CI runs the same target.

| Crate | Responsibility |
|---|---|
| `ob-manifest` | **landed.** canonical JSON, sha256, landing-zone paths and corruption checks; parity with Python via `testdata/parity.json` |
| `ob-ingest` | source connectors, rate limiting, resumable backfills |
| `ob-ontology` | ontology codegen: typed accessors, Iceberg DDL, serving schema |
| `ob-compute` | DataFusion query plans, point-in-time resolution, screener scans |
| `ob-cli` | the `ob` binary |

The Python implementation in `python/ob/` is the reference semantics. A crate
replaces a module only when it passes the same golden hashes — byte for byte,
not approximately. That is the acceptance test for every crate here.

Owner: Data Platform Engineer, with the CTO as review gate.
