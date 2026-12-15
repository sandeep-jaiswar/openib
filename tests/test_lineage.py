"""OpenLineage events (P2): derived from the receipt, deterministic, and complete."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "python"))

from ob import cli, lineage  # noqa: E402

RECEIPT = {
    "logical_date": "2026-10-09",
    "profile": "fixture",
    "git_sha": "abc",
    "ontology_version": "1.1.0-p1",
    "sink": "jsonl",
    "source_versions": {"fixture-companyfacts": "fixture-companyfacts@2026-10-09"},
    "manifest_sha256": {"fixture-companyfacts": ["a" * 64, "b" * 64]},
    "table_sha256": {"objects.issuer": "c" * 64, "silver.financial_fact": "d" * 64},
    "run_sha256": "e" * 64,
}


class TestEvents(unittest.TestCase):
    def events(self) -> list[dict]:
        return lineage.run_events(RECEIPT, start_time="t0", end_time="t1")

    def test_start_then_complete_with_one_run_id(self) -> None:
        start, complete = self.events()
        self.assertEqual((start["eventType"], complete["eventType"]), ("START", "COMPLETE"))
        self.assertEqual(start["run"]["runId"], complete["run"]["runId"])

    def test_start_has_inputs_but_no_outputs(self) -> None:
        start, _ = self.events()
        self.assertEqual(len(start["inputs"]), 1)
        self.assertEqual(start["outputs"], [])

    def test_complete_outputs_are_exactly_the_written_tables(self) -> None:
        _, complete = self.events()
        names = sorted(o["name"] for o in complete["outputs"])
        self.assertEqual(names, ["warehouse.objects.issuer", "warehouse.silver.financial_fact"])

    def test_run_id_is_a_function_of_the_run_content(self) -> None:
        again = dict(RECEIPT)
        self.assertEqual(lineage.run_id(RECEIPT), lineage.run_id(again))
        changed = dict(RECEIPT, run_sha256="f" * 64)
        self.assertNotEqual(lineage.run_id(RECEIPT), lineage.run_id(changed))

    def test_event_times_never_reach_the_run_id(self) -> None:
        a = lineage.run_events(RECEIPT, start_time="x", end_time="y")
        b = lineage.run_events(RECEIPT, start_time="p", end_time="q")
        self.assertEqual(a[1]["run"]["runId"], b[1]["run"]["runId"])
        self.assertNotEqual(a[1]["eventTime"], b[1]["eventTime"])


class TestCliEmitsEvents(unittest.TestCase):
    def test_a_run_writes_two_events_beside_the_warehouse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code = cli.main(["--data-root", tmp, "run", "--date", "2026-10-09",
                             "--profile", "fixture", "--offline"])
            self.assertEqual(code, 0)
            lines = (Path(tmp) / "lineage" / "2026-10-09.jsonl").read_text().splitlines()
            self.assertEqual([json.loads(line)["eventType"] for line in lines],
                             ["START", "COMPLETE"])


if __name__ == "__main__":
    unittest.main()
