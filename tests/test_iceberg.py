"""Iceberg sink (P1). Runs only where the lakehouse extra is installed."""

from __future__ import annotations

import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "python"))

try:
    import pyiceberg  # noqa: F401

    HAVE_ICEBERG = True
except ImportError:
    HAVE_ICEBERG = False


@unittest.skipUnless(HAVE_ICEBERG, "lakehouse extra (pyiceberg) not installed")
class TestIcebergSink(unittest.TestCase):
    def setUp(self) -> None:
        from ob import iceberg_sink

        self.sink = iceberg_sink
        self.tmp = tempfile.TemporaryDirectory()
        self.catalog = iceberg_sink.open_catalog(Path(self.tmp.name))
        self.rows = [
            {"k": "b", "v": Decimal("1.10"), "fy": 2024},
            {"k": "a", "v": Decimal("2"), "fy": None},
        ]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_round_trip_is_verified_and_digest_is_stable(self) -> None:
        first = self.sink.write_table(self.catalog, "t_one", self.rows, ["k"])
        again = self.sink.write_table(self.catalog, "t_one", list(reversed(self.rows)), ["k"])
        self.assertEqual(first, again)

    def test_overwrite_replaces_rather_than_appends(self) -> None:
        self.sink.write_table(self.catalog, "t_two", self.rows, ["k"])
        self.sink.write_table(self.catalog, "t_two", self.rows[:1], ["k"])
        back = self.catalog.load_table(f"{self.sink.NAMESPACE}.t_two").scan().to_arrow()
        self.assertEqual(back.num_rows, 1)

    def test_prune_drops_tables_the_run_did_not_write(self) -> None:
        self.sink.write_table(self.catalog, "keep_me", self.rows, ["k"])
        self.sink.write_table(self.catalog, "stale", self.rows, ["k"])
        dropped = self.sink.prune(self.catalog, {"keep_me"})
        self.assertEqual(dropped, ["stale"])
        names = {t[-1] for t in self.catalog.list_tables(self.sink.NAMESPACE)}
        self.assertEqual(names, {"keep_me"})


if __name__ == "__main__":
    unittest.main()
