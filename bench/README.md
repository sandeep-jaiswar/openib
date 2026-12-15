# Benchmarks (P1)

The performance targets from the build plan, to be wired as CI regression gates
on an 8-core / 32 GB Ubuntu box. These are gates, not aspirations: a PR that
regresses one fails.

| Operation | Target |
|---|---|
| Daily incremental run | < 10 min wall clock |
| Cold full rebuild, all history | < 2 h |
| Ontology point query (issuer + all linked objects) | p95 < 50 ms |
| Issuer profile assembly (20y history, all links) | p95 < 200 ms |
| Screener scan (full equity universe, 20y fundamentals, 10 predicates) | p95 < 1 s |
| API cold start | < 2 s |

**These numbers are gates against the Parquet/Arrow/DataFusion stack, not
against the P0 JSONL sink.** A full-universe screener scan over JSONL is
nowhere near a 1 s p95, and nobody should quote these against the current
implementation — see [ADR 0006](../docs/adr/0006-jsonl-sink-before-parquet.md).

Profiling: Bloomberg memray for Python memory, criterion for Rust, flamegraph
for both.

Owner: Data Quality Engineer (the gates) with the Data Platform Engineer (the
performance).

## Measured so far (P2 reference server)

`make bench BENCH_FACTS=1000000 BENCH_ISSUERS=10000` runs `bench/latency.py`:
a seeded synthetic warehouse, the real HTTP server on localhost, JSONL sink,
one machine. These are measurements of the reference server, not of the gates
above.

| Endpoint | Before per-key indexes, p95 | After, p95 | Target |
|---|---|---|---|
| point query `/facts?issuer&concept&as_of` | 215 ms | 1.2 ms | < 50 ms |
| issuer profile `/issuers/{key}?as_of` | 177 ms | 1.6 ms | < 200 ms |
| scan `/facts?concept&limit` (one predicate) | 753 ms | 449 ms | < 1 s (10 predicates, full universe) |
| cold start, first query after loading the fact table | 3.7 s | 3.7 s | API cold start < 2 s |

What these numbers do and do not say:

- The index removed the scan from the point query and the profile. Their
  latency no longer grows with table size, which the before column showed.
- The scan is still linear in the rows that match the predicate, and it sorts
  them for the as-of rule. A screener over the full universe with ten predicates
  is not measured here.
- Cold start is dominated by parsing the JSONL table on first use. It misses the
  2 s target at 1M facts. Parquet is the likely fix, but it is not measured yet.
- Everything is single-machine and in-process except the client. Nothing here
  measures the Parquet/Arrow/DataFusion stack the gates are written for.
