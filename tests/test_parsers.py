"""Parser purity and per-source behaviour (P1). Offline, stdlib only."""

from __future__ import annotations

import ast
import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "python"))

from ob import parsers  # noqa: E402

FIXTURES = REPO_ROOT / "tests" / "fixtures"
SHA = "a" * 64


def load_fixture(*parts: str) -> bytes:
    return (FIXTURES.joinpath(*parts)).read_bytes()


class TestPurity(unittest.TestCase):
    def test_parsers_cannot_reach_the_network_clock_or_environment(self) -> None:
        """Same reason as the warehouse guard: a parser that fetched or read the
        clock would break D1 and D4 without any fixture noticing."""
        tree = ast.parse((REPO_ROOT / "python" / "ob" / "parsers.py").read_text())
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        forbidden = {"urllib", "http", "socket", "requests", "httpx", "os", "time", "random"}
        self.assertEqual(imported & forbidden, set())

    def test_no_float_can_reach_a_row(self) -> None:
        rows = parsers.parse_ecb_sdmx_json(load_fixture("ecb", "eur-usd-daily.json"),
                                           provenance_sha256=SHA)["observations"]
        for row in rows:
            self.assertIsInstance(row["value"], Decimal)


class TestECB(unittest.TestCase):
    def test_observations_and_series_from_the_captured_document(self) -> None:
        out = parsers.parse_ecb_sdmx_json(load_fixture("ecb", "eur-usd-daily.json"),
                                          provenance_sha256=SHA)
        self.assertEqual(len(out["observations"]), 5)
        self.assertEqual(out["series"][0]["series_id"], "ecb-sdmx:EXR:D.USD.EUR.SP00.A")
        self.assertEqual(out["series"][0]["unit"], "USD per EUR")
        # Knowledge is the document's own prepared stamp, not the clock.
        self.assertEqual({r["knowledge_time"] for r in out["observations"]}, {"2026-12-15"})

    def test_observations_without_a_value_are_skipped(self) -> None:
        doc = json.loads(load_fixture("ecb", "eur-usd-daily.json"))
        obs = doc["dataSets"][0]["series"]["0:0:0:0:0"]["observations"]
        first = next(iter(obs))
        obs[first] = [None, 0, 0, None, None]
        out = parsers.parse_ecb_sdmx_json(json.dumps(doc).encode(), provenance_sha256=SHA)
        self.assertEqual(len(out["observations"]), 4)


class TestTreasury(unittest.TestCase):
    def test_rates_keep_their_exact_decimal_text(self) -> None:
        out = parsers.parse_treasury_avg_rates(load_fixture("treasury", "avg-interest-rates.json"),
                                               provenance_sha256=SHA)
        self.assertEqual(len(out["observations"]), 6)
        self.assertTrue(all(r["unit"] == "percent" for r in out["observations"]))
        self.assertIn(Decimal("4.101"), {r["value"] for r in out["observations"]})

    def test_null_rates_are_skipped(self) -> None:
        doc = {"data": [{"record_date": "2026-11-30", "security_type_desc": "M",
                         "security_desc": "Bills", "avg_interest_rate_amt": None}]}
        out = parsers.parse_treasury_avg_rates(json.dumps(doc).encode(), provenance_sha256=SHA)
        self.assertEqual(out["observations"], [])


class TestFRED(unittest.TestCase):
    def test_missing_dots_are_skipped_and_vintage_is_knowledge_time(self) -> None:
        out = parsers.parse_fred_observations(load_fixture("fred", "dgs10.json"),
                                              provenance_sha256=SHA, series_id="DGS10")
        self.assertEqual(
            [r["valid_from"] for r in out["observations"]], ["2026-12-09", "2026-12-11"]
        )
        self.assertEqual({r["knowledge_time"] for r in out["observations"]}, {"2026-12-15"})
        self.assertEqual(out["observations"][0]["unit"], "Percent")

    def test_a_series_must_be_declared(self) -> None:
        with self.assertRaises(parsers.TransformError):
            parsers.parse_fred_observations(load_fixture("fred", "dgs10.json"),
                                            provenance_sha256=SHA)


class TestGLEIF(unittest.TestCase):
    def test_records_map_to_lei_keyed_issuers(self) -> None:
        out = parsers.parse_gleif_lei_records(load_fixture("gleif", "lei-records.json"),
                                              provenance_sha256=SHA)
        self.assertEqual(len(out["issuers"]), 3)
        for issuer in out["issuers"]:
            self.assertTrue(issuer["issuer_key"].startswith("lei:"))
            self.assertIsNone(issuer["cik"])

    def test_records_without_a_legal_name_are_skipped(self) -> None:
        doc = {"data": [{"attributes": {"lei": "ABC", "entity": {}}}]}
        out = parsers.parse_gleif_lei_records(json.dumps(doc).encode(), provenance_sha256=SHA)
        self.assertEqual(out["issuers"], [])


class TestRegistry(unittest.TestCase):
    def test_every_source_id_in_the_registry_has_a_parser_or_is_knowingly_absent(self) -> None:
        registered = {p.stem for p in (REPO_ROOT / "sources").glob("*.toml")}
        without_parser = registered - set(parsers.PARSERS)
        # OpenFIGI is the one source that is fetch-only in P1, by design.
        self.assertEqual(without_parser, {"openfigi"})


if __name__ == "__main__":
    unittest.main()
