"""Parquet sink (P1). Runs only where the lakehouse extra is installed."""

from __future__ import annotations

import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "python"))

try:
    import pyarrow  # noqa: F401

    HAVE_PYARROW = True
except ImportError:
    HAVE_PYARROW = False


@unittest.skipUnless(HAVE_PYARROW, "lakehouse extra (pyarrow) not installed")
class TestParquetSink(unittest.TestCase):
    def setUp(self) -> None:
        from ob import parquet_sink

        self.sink = parquet_sink
        self.rows = [
            {"k": "b", "v": Decimal("1.10"), "note": None},
            {"k": "a", "v": Decimal("0.1") + Decimal("0.2"), "flag": True},
            {"k": "c", "v": Decimal("-7")},
        ]

    def test_same_rows_give_the_same_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            first = self.sink.write_table(Path(tmp) / "a.parquet", self.rows, ["k"])
            second = self.sink.write_table(
                Path(tmp) / "b.parquet", list(reversed(self.rows)), ["k"]
            )
        self.assertEqual(first, second)

    def test_decimals_round_trip_as_exact_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.parquet"
            self.sink.write_table(path, self.rows, ["k"])
            back = self.sink.read_table(path)
        self.assertEqual([r["k"] for r in back], ["a", "b", "c"])
        self.assertEqual(back[0]["v"], "0.3")
        self.assertEqual(back[1]["v"], "1.10")
        self.assertIsNone(back[1]["note"])

    def test_no_float_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.parquet"
            self.sink.write_table(path, [{"k": "x", "v": Decimal("2.5")}], ["k"])
            self.assertEqual(self.sink.read_table(path)[0]["v"], "2.5")


if __name__ == "__main__":
    unittest.main()
