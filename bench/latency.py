"""Latency of the serving API on a synthetic warehouse (P2 bench).

Builds a deterministic synthetic warehouse of N financial facts (seeded, so
reruns are identical), starts the real HTTP server on localhost, and measures
p50/p95 per endpoint over repeated requests. Also measures the cold start:
time from loading the first table to the first healthy answer.

These are measurements of the JSONL reference server on one machine, not the
gates in bench/README.md. Those gates are for the Parquet/Arrow/DataFusion
stack at production scale, and this run says nothing about that stack.

Usage:  python bench/latency.py --facts 200000 --requests 200
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import tempfile
import threading
import time
import urllib.request
from decimal import Decimal
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "python"))

from ob import canonical, ontology, reader, serve  # noqa: E402

CONCEPTS = ["Revenues", "Assets", "NetIncomeLoss", "OperatingIncomeLoss", "Liabilities"]


def synthetic_warehouse(root: Path, n_facts: int, n_issuers: int, seed: int) -> None:
    rng = random.Random(seed)
    issuers = [
        {
            "issuer_key": f"cik:{i:010d}",
            "name": f"ISSUER {i:06d}",
            "cik": str(i),
            "lei": None,
            "jurisdiction": None,
        }
        for i in range(1, n_issuers + 1)
    ]
    facts = []
    for n in range(n_facts):
        issuer = issuers[n % n_issuers]
        year = 2010 + (n // (n_issuers * len(CONCEPTS))) % 15
        accession = f"{issuer['cik']}-{year}-{n:08d}"
        facts.append(
            {
                "issuer_key": issuer["issuer_key"],
                "entity_name": issuer["name"],
                "cik": issuer["cik"],
                "taxonomy": "us-gaap",
                "concept": CONCEPTS[n % len(CONCEPTS)],
                "unit": "USD",
                "value": Decimal(rng.randint(1, 10**12)),
                "valid_from": f"{year}-01-01",
                "valid_to": f"{year}-12-31",
                "knowledge_time": f"{year + 1}-02-15",
                "accession_number": accession,
                "form": "10-K",
                "fiscal_year": year,
                "fiscal_period": "FY",
                "periodicity": "duration",
                "provenance_sha256": "0" * 64,
            }
        )
    warehouse = root / "warehouse"
    canonical.write_table(warehouse / "silver" / "financial_fact.jsonl", facts,
                          ["issuer_key", "concept", "unit", "valid_from", "valid_to",
                           "knowledge_time", "accession_number"])
    canonical.write_table(warehouse / "objects" / "issuer.jsonl", issuers, ["issuer_key"])
    canonical.write_table(warehouse / "objects" / "filing.jsonl", [
        {"accession_number": f["accession_number"], "issuer_key": f["issuer_key"],
         "form": "10-K", "filed_date": f["knowledge_time"], "fiscal_year": f["fiscal_year"],
         "fiscal_period": "FY"} for f in facts[: min(len(facts), 50_000)]
    ], ["accession_number"])
    runs = root / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    (runs / "2026-10-09.json").write_text(json.dumps({"sink": "jsonl"}), encoding="utf-8")


def timed(url: str) -> float:
    start = time.perf_counter()
    with urllib.request.urlopen(url, timeout=30) as resp:
        resp.read()
    return (time.perf_counter() - start) * 1000.0


def p(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(pct * (len(ordered) - 1))))]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("--facts", type=int, default=200_000)
    parser.add_argument("--issuers", type=int, default=2_000)
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--seed", type=int, default=20261216)
    args = parser.parse_args()

    onto = ontology.load(REPO_ROOT / "ontology" / "v1.toml")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        t0 = time.perf_counter()
        synthetic_warehouse(root, args.facts, args.issuers, args.seed)
        print(f"synthetic warehouse: {args.facts} facts, {args.issuers} issuers "
              f"(built in {time.perf_counter() - t0:.1f}s)")

        reader.clear_cache()
        server = serve.make_server(root, onto, "127.0.0.1", 0)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        threading.Thread(target=server.serve_forever, daemon=True).start()

        # Cold start: first request loads the fact table from disk.
        cold = timed(f"{base}/healthz")
        first_query = timed(f"{base}/facts?issuer=cik:0000000001&concept=Revenues")
        print(f"cold start: healthz {cold:.1f} ms; first point query {first_query:.1f} ms")

        rng = random.Random(args.seed)
        cases = {
            "point query  /facts?issuer&concept&as_of": lambda: (
                f"{base}/facts?issuer=cik:{rng.randint(1, args.issuers):010d}"
                f"&concept=Revenues&as_of=2030-01-01&limit=50"),
            "profile      /issuers/{key}?as_of": lambda: (
                f"{base}/issuers/cik:{rng.randint(1, args.issuers):010d}?as_of=2030-01-01"),
            "scan         /facts?concept&limit": lambda: (
                f"{base}/facts?concept=Assets&as_of=2030-01-01&limit=10"),
        }
        print(f"{'endpoint':<44}{'p50 ms':>10}{'p95 ms':>10}{'max ms':>10}")
        for label, make_url in cases.items():
            samples = [timed(make_url()) for _ in range(args.requests)]
            print(f"{label:<44}{statistics.median(samples):>10.1f}"
                  f"{p(samples, 0.95):>10.1f}{max(samples):>10.1f}")
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
