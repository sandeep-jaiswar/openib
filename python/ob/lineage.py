"""OpenLineage run events for `ob run` (P2).

Two events per run, START and COMPLETE, in the OpenLineage RunEvent shape. Inputs
are the landed sources, with the hashes of their documents. Outputs are the
warehouse tables, with their content digests. Both come from the run receipt, so
the lineage cannot disagree with what was written.

The run id is derived from the run's content hash, not drawn at random, so a
reproduced run emits the same run id (D4). The event times are the one place a
clock is read, at the CLI edge, and they are metadata only: nothing in the
warehouse reads them.

Events are written to data/lineage/<date>.jsonl. Marquez or any OpenLineage
consumer can ingest them. This module does not talk to a server.
"""

from __future__ import annotations

import uuid
from typing import Any

from . import canonical

NAMESPACE = "openib"
PRODUCER = "https://github.com/sandeep-jaiswar/openib"
SCHEMA_URL = "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunEvent"
_RUN_NAMESPACE = uuid.UUID("6b1c2f0e-5d1a-4e8e-9a3b-0d6f2c7e9a10")


def run_id(receipt: dict[str, Any]) -> str:
    return str(uuid.uuid5(_RUN_NAMESPACE, receipt["run_sha256"]))


def _event(
    kind: str,
    receipt: dict[str, Any],
    *,
    event_time: str,
    inputs: list[dict],
    outputs: list[dict],
) -> dict[str, Any]:
    return {
        "eventType": kind,
        "eventTime": event_time,
        "producer": PRODUCER,
        "schemaURL": SCHEMA_URL,
        "run": {
            "runId": run_id(receipt),
            "facets": {
                "openibRun": {
                    "_producer": PRODUCER,
                    "_schemaURL": f"{PRODUCER}#run",
                    "logicalDate": receipt["logical_date"],
                    "profile": receipt["profile"],
                    "gitSha": receipt["git_sha"],
                    "ontologyVersion": receipt["ontology_version"],
                    "sink": receipt.get("sink", "jsonl"),
                }
            },
        },
        "job": {"namespace": NAMESPACE, "name": f"ob.run.{receipt['profile']}"},
        "inputs": inputs,
        "outputs": outputs,
    }


def run_events(receipt: dict[str, Any], *, start_time: str, end_time: str) -> list[dict]:
    """START and COMPLETE events for one run, derived only from its receipt."""
    inputs = [
        {
            "namespace": NAMESPACE,
            "name": source_id,
            "facets": {
                "openibProvenance": {
                    "_producer": PRODUCER,
                    "_schemaURL": f"{PRODUCER}#provenance",
                    "manifestSha256": sorted(digests),
                    "sourceVersion": receipt["source_versions"].get(source_id),
                }
            },
        }
        for source_id, digests in sorted(receipt["manifest_sha256"].items())
    ]
    outputs = [
        {
            "namespace": NAMESPACE,
            "name": f"warehouse.{table}",
            "facets": {
                "openibContent": {
                    "_producer": PRODUCER,
                    "_schemaURL": f"{PRODUCER}#content",
                    "sha256": digest,
                }
            },
        }
        for table, digest in sorted(receipt["table_sha256"].items())
    ]
    return [
        _event("START", receipt, event_time=start_time, inputs=inputs, outputs=[]),
        _event("COMPLETE", receipt, event_time=end_time, inputs=inputs, outputs=outputs),
    ]


def dumps_lines(events: list[dict]) -> str:
    return "".join(canonical.dumps(event) + "\n" for event in events)
