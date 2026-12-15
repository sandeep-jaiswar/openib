# ADR 0007 — Lakehouse sinks are verified by content, not by container bytes

**Status:** accepted · **Date:** 2026-12-16

## Context

P1 adds Parquet and Iceberg next to the JSONL sink. Parquet file bytes depend on
the writer version, and Iceberg metadata carries wall-clock timestamps and random
file names. Neither can satisfy D5 as a byte-for-byte hash of the file.

## Decision

1. **Pin what the bytes depend on.** Parquet and Iceberg dependencies are pinned
   exactly in the `lakehouse` extra and recorded in the run receipt.
2. **Verify the content, not the metadata.** The Iceberg digest is taken over the
   rows read back from the table, in the canonical line format. It is compared
   against the digest of the all-text form of the input rows. A mismatch refuses
   the write.
3. **One representation at a time.** The warehouse is keyed by logical date, and
   each run replaces its tables. The receipt names the sink that wrote them, and
   `query` reads that sink. Stale files from another sink are removed, and stale
   Iceberg tables this run did not write are dropped.
4. **Profiles build only their own sources.** Otherwise a second profile run on
   the same date would leak into the first one's golden.

## Consequences

- Golden hashes are per sink: `fixture-<date>.json`, `fixture-parquet-<date>.json`,
  `fixture-iceberg-<date>.json`. A change to one does not imply a change to the
  others.
- The lakehouse sinks store every cell as text, so typed values are not
  preserved until the P2 ontology codegen. This is a stated limit, not a hidden one.
- Metadata is not reproducible and is not claimed to be.
