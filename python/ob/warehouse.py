"""Transforms: landing zone -> bronze -> silver -> ontology.

The parsing itself lives in parsers.py, which is pure. This module only
orchestrates: it reads manifests, asks the registered parser for each blob, and
writes canonical tables. It may not open a socket, read the clock or read the
environment (D1, D4). That restriction is what makes `ob rebuild` in 2027
reproduce 2024 byte for byte.
"""

from __future__ import annotations

from pathlib import Path

from . import canonical, fetch
from .ontology import Ontology
from .parsers import PARSERS, TransformError, issuer_key

__all__ = ["PARSERS", "TransformError", "as_of", "build", "issuer_key", "source_consumption"]

BRONZE = "bronze"
SILVER = "silver"
OBJECTS = "objects"
LINKS = "links"


def source_consumption(manifests: list[dict]) -> tuple[list[str], list[str]]:
    """Split manifest source ids into (consumed, unconsumed) by the transforms.

    Recorded in the run receipt so a reader can tell which landed sources
    actually reached the warehouse.
    """
    consumed = sorted({m["source_id"] for m in manifests if m["source_id"] in PARSERS})
    unconsumed = sorted({m["source_id"] for m in manifests if m["source_id"] not in PARSERS})
    return consumed, unconsumed


def _table_name(stem: Path) -> str:
    return f"{stem.parent.name}_{stem.name}"


def _write(sink: str, stem: Path, rows, sort_keys, *, catalog=None) -> str:
    """One writer for every table. The sink picks the container, never the bytes' meaning.

    The other container's file for the same table is removed, so the warehouse
    always holds exactly one representation: the last run's. Otherwise a reader
    could pick up a stale table from an earlier sink.
    """
    if sink == "iceberg":
        from . import iceberg_sink

        if catalog is None:
            raise TransformError("iceberg sink needs an open catalog")
        return iceberg_sink.write_table(catalog, _table_name(stem), rows, sort_keys)
    if sink == "parquet":
        from . import parquet_sink

        target, stale = stem.with_suffix(".parquet"), stem.with_suffix(".jsonl")
        digest = parquet_sink.write_table(target, rows, sort_keys)
    elif sink == "jsonl":
        target, stale = stem.with_suffix(".jsonl"), stem.with_suffix(".parquet")
        digest = canonical.write_table(target, rows, sort_keys)
    else:
        raise TransformError(f"unknown sink {sink!r}")
    if stale.exists():
        stale.unlink()
    return digest


def build(
    *,
    data_root: Path,
    logical_date: str,
    ontology: Ontology,
    source_ids: set[str] | None = None,
    sink: str = "jsonl",
) -> dict[str, str]:
    """Run every transform for one logical date. Returns table -> SHA-256.

    source_ids limits the build to one profile's sources. The warehouse is keyed
    by date, so without this a fixture-p1 run would leak into the fixture build
    of the same date and break its golden hashes.
    """
    manifests = fetch.read_manifests(data_root, logical_date)
    if source_ids is not None:
        manifests = [m for m in manifests if m["source_id"] in source_ids]
    if not manifests:
        raise TransformError(
            f"no manifests for {logical_date}; run the fetch step first"
        )

    bronze: dict[str, list[dict]] = {}
    for manifest in manifests:
        parser = PARSERS.get(manifest["source_id"])
        if parser is None:
            # Not an error, but not silent either: source_consumption() reports
            # it and the run receipt records it.
            continue
        for blob in manifest["blobs"]:
            payload = fetch.load_blob(data_root, blob["sha256"])
            rows_by_table = parser(
                payload,
                provenance_sha256=blob["sha256"],
                endpoint_key=blob["endpoint_key"],
                series_id=blob.get("series_id"),
            )
            for table, rows in rows_by_table.items():
                bronze.setdefault(table, []).extend(rows)

    bronze_facts = bronze.get("facts", [])
    warehouse = data_root / "warehouse"
    hashes: dict[str, str] = {}
    catalog = None
    if sink == "iceberg":
        from . import iceberg_sink

        catalog = iceberg_sink.open_catalog(data_root)

    def write(stem: Path, rows, sort_keys) -> str:
        return _write(sink, stem, rows, sort_keys, catalog=catalog)

    hashes[f"{BRONZE}.companyfacts"] = write(
        warehouse / BRONZE / "companyfacts",
        bronze_facts,
        ["issuer_key", "taxonomy", "concept", "unit", "valid_from", "valid_to",
         "knowledge_time", "accession_number"],
    )

    spec = ontology.objects["FinancialFact"]
    silver_facts = [
        {prop.name: row[prop.name] for prop in spec.properties if prop.name in row}
        | {
            "valid_from": row["valid_from"],
            "valid_to": row["valid_to"],
            "knowledge_time": row["knowledge_time"],
        }
        for row in bronze_facts
    ]
    hashes[f"{SILVER}.financial_fact"] = write(
        warehouse / SILVER / "financial_fact",
        _dedupe(silver_facts, spec.primary_key),
        list(spec.sort_key),
    )

    issuers = _dedupe(
        [
            {
                "issuer_key": row["issuer_key"],
                "name": row["entity_name"],
                "cik": row["cik"],
                "lei": None,
                "jurisdiction": None,
            }
            for row in bronze_facts
        ]
        + bronze.get("issuers", []),
        ("issuer_key",),
    )
    hashes[f"{OBJECTS}.issuer"] = write(
        warehouse / OBJECTS / "issuer", issuers, ["issuer_key"]
    )

    filings = _dedupe(
        [
            {
                "accession_number": row["accession_number"],
                "issuer_key": row["issuer_key"],
                "form": row["form"],
                "filed_date": row["knowledge_time"],
                "fiscal_year": row["fiscal_year"],
                "fiscal_period": row["fiscal_period"],
            }
            for row in bronze_facts
        ],
        ("accession_number",),
    )
    hashes[f"{OBJECTS}.filing"] = write(
        warehouse / OBJECTS / "filing", filings, ["accession_number"]
    )

    hashes[f"{LINKS}.filedBy"] = write(
        warehouse / LINKS / "filed_by",
        _dedupe(
            [
                {"accession_number": f["accession_number"], "issuer_key": f["issuer_key"]}
                for f in filings
            ],
            ("accession_number", "issuer_key"),
        ),
        ["accession_number", "issuer_key"],
    )

    hashes[f"{LINKS}.reportsFact"] = write(
        warehouse / LINKS / "reports_fact",
        _dedupe(
            [
                {
                    "accession_number": row["accession_number"],
                    "issuer_key": row["issuer_key"],
                    "concept": row["concept"],
                    "unit": row["unit"],
                    "valid_to": row["valid_to"],
                }
                for row in bronze_facts
            ],
            ("accession_number", "issuer_key", "concept", "unit", "valid_to"),
        ),
        ["accession_number", "issuer_key", "concept", "unit", "valid_to"],
    )

    # Public series tables exist only when a source produced series, so a run
    # without them has exactly the same table set as before P1.
    observations = bronze.get("observations", [])
    if observations:
        obs_spec = ontology.objects["SeriesObservation"]
        hashes[f"{OBJECTS}.series_observation"] = write(
        warehouse / OBJECTS / "series_observation",
            _dedupe(observations, obs_spec.primary_key),
            list(obs_spec.sort_key),
        )
        hashes[f"{OBJECTS}.economic_series"] = write(
        warehouse / OBJECTS / "economic_series",
            _dedupe(bronze.get("series", []), ("series_id",)),
            ["series_id"],
        )

    if catalog is not None:
        from . import iceberg_sink

        # Tables from an earlier run that this run did not write are removed, so
        # the lakehouse holds exactly this warehouse's tables.
        iceberg_sink.prune(catalog, {key.replace(".", "_") for key in hashes})
    return hashes


def _dedupe(rows: list[dict], key: tuple[str, ...]) -> list[dict]:
    """Last-write-wins on an explicit key, with a deterministic ordering first.

    Two identical keys from one run mean the source repeated itself; sorting
    before the collapse means which copy survives does not depend on
    dict or filesystem iteration order.
    """
    seen: dict[tuple, dict] = {}
    for row in sorted(rows, key=lambda r: canonical.sort_key(r, key)):
        seen[tuple(canonical.orderable(row.get(k)) for k in key)] = row
    return list(seen.values())


def as_of(
    facts: list[dict], *, knowledge_date: str
) -> list[dict]:
    """"As we knew it on date X."

    The query that bitemporality exists to answer: for each
    (issuer, concept, unit, period), the latest value whose knowledge_time is
    on or before X. A restatement filed after X is invisible here, which is the
    whole point (D2).
    """
    latest: dict[tuple, dict] = {}
    for fact in sorted(
        (f for f in facts if f["knowledge_time"] <= knowledge_date),
        key=lambda f: (f["knowledge_time"], f["accession_number"]),
    ):
        latest[
            (fact["issuer_key"], fact["concept"], fact["unit"],
             fact["valid_from"], fact["valid_to"])
        ] = fact
    return sorted(
        latest.values(),
        key=lambda f: canonical.sort_key(
            f, ["issuer_key", "concept", "unit", "valid_from", "valid_to"]
        ),
    )


def as_of_series(observations: list[dict], *, knowledge_date: str) -> list[dict]:
    """"As we knew it on date X" for series observations.

    The latest observation per (series, date) whose knowledge_time is on or
    before X. Observations have no accession number, so ties on knowledge_time
    break on the canonical text of the row, which is still a total order.
    """
    latest: dict[tuple, dict] = {}
    for obs in sorted(
        (o for o in observations if o["knowledge_time"] <= knowledge_date),
        key=lambda o: (o["knowledge_time"], canonical.dumps(o)),
    ):
        latest[(obs["series_id"], obs["valid_from"], obs["valid_to"])] = obs
    return sorted(
        latest.values(),
        key=lambda o: canonical.sort_key(o, ["series_id", "valid_from", "valid_to"]),
    )
