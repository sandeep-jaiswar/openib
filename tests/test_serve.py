"""Serving API (P2): answers are as-of, paged, deterministic, and bounded.

Runs a real server on an ephemeral localhost port against a warehouse built
from the vendored P1 fixtures. No external network.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "python"))

from ob import cli, ontology, reader, serve  # noqa: E402


class ServerTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        data_root = Path(cls.tmp.name)
        code = cli.main(["--data-root", str(data_root), "run", "--date", "2026-10-09",
                         "--profile", "fixture-p1", "--offline"])
        assert code == 0
        reader.clear_cache()
        onto = ontology.load(REPO_ROOT / "ontology" / "v1.toml")
        cls.server = serve.make_server(data_root, onto, "127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()
        reader.clear_cache()

    def get(self, path: str) -> tuple[int, dict, bytes]:
        try:
            with urllib.request.urlopen(self.base + path, timeout=10) as resp:
                raw = resp.read()
                return resp.status, json.loads(raw), raw
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            return exc.code, json.loads(raw), raw

    def fetch(self, path: str) -> tuple[int, dict]:
        status, body, _ = self.get(path)
        return status, body


class TestRoutes(ServerTestCase):
    def test_health_reports_ontology_and_sink(self) -> None:
        status, body = self.fetch("/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(body["sink"], "jsonl")
        self.assertEqual(body["ontology_version"], "1.1.0-p1")

    def test_issuers_are_paged_and_totalled(self) -> None:
        status, body = self.fetch("/issuers?limit=2&offset=1")
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 5)
        self.assertEqual(len(body["items"]), 2)
        self.assertEqual(body["offset"], 1)

    def test_limit_is_capped(self) -> None:
        _, body = self.fetch("/issuers?limit=50000")
        self.assertEqual(body["limit"], serve.MAX_LIMIT)

    def test_profile_is_as_of_the_requested_date(self) -> None:
        _, early = self.fetch("/issuers/cik:0000320193?as_of=2025-06-30")
        _, late = self.fetch("/issuers/cik:0000320193?as_of=2026-10-09")
        revenue = lambda body: next(  # noqa: E731
            f["value"] for f in body["facts"]["items"]
            if f["concept"] == "Revenues" and f["valid_to"] == "2024-09-28"
        )
        self.assertEqual(revenue(early), "391035000000")
        self.assertEqual(revenue(late), "390912000000")

    def test_unknown_issuer_is_404(self) -> None:
        status, body = self.fetch("/issuers/cik:9999999999")
        self.assertEqual(status, 404)
        self.assertIn("error", body)

    def test_facts_filter_by_concept_and_date(self) -> None:
        _, body = self.fetch("/facts?concept=Revenues&as_of=2025-06-30")
        self.assertTrue(body["items"])
        self.assertTrue(all(f["concept"] == "Revenues" for f in body["items"]))

    def test_series_observations_are_as_of_and_skip_missing_values(self) -> None:
        status, body = self.fetch("/series/fred:DGS10/observations?limit=100")
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 2)  # the FRED fixture's "." is never loaded
        self.assertEqual(body["series_id"], "fred:DGS10")

    def test_unknown_series_is_404(self) -> None:
        status, _ = self.fetch("/series/nope/observations")
        self.assertEqual(status, 404)

    def test_bad_parameters_are_400(self) -> None:
        self.assertEqual(self.fetch("/facts?as_of=2026-13-01")[0], 400)
        self.assertEqual(self.fetch("/issuers?limit=abc")[0], 400)
        self.assertEqual(self.fetch("/issuers?limit=0")[0], 400)

    def test_unknown_route_is_404(self) -> None:
        self.assertEqual(self.fetch("/nothing/here")[0], 404)

    def test_same_request_gives_identical_bytes(self) -> None:
        _, _, first = self.get("/facts?as_of=2025-06-30&limit=3")
        _, _, second = self.get("/facts?as_of=2025-06-30&limit=3")
        self.assertEqual(first, second)
        self.assertTrue(first)

    def test_ontology_lists_every_declared_type(self) -> None:
        _, body = self.fetch("/ontology")
        onto = ontology.load(REPO_ROOT / "ontology" / "v1.toml")
        self.assertEqual(body["objects"], sorted(onto.objects))
        self.assertEqual(set(body["links"]), set(onto.links))


class TestReaderCache(unittest.TestCase):
    def test_a_new_run_invalidates_the_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp)
            cli.main(["--data-root", tmp, "run", "--date", "2026-10-09",
                      "--profile", "fixture", "--offline"])
            reader.clear_cache()
            before = len(reader.load(data_root, "objects", "issuer"))
            cli.main(["--data-root", tmp, "run", "--date", "2026-10-09",
                      "--profile", "fixture-p1", "--offline"])
            after = len(reader.load(data_root, "objects", "issuer"))
            self.assertEqual((before, after), (2, 5))
            reader.clear_cache()


if __name__ == "__main__":
    unittest.main()
