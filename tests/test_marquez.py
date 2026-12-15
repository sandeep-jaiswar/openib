"""Lineage push against a real local HTTP server (no network, no mocks of urllib)."""

from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "python"))

from ob import lineage, marquez  # noqa: E402


def _receipt() -> dict:
    return {
        "run_sha256": "a" * 64,
        "logical_date": "2026-10-09",
        "profile": "fixture",
        "git_sha": "deadbeef",
        "ontology_version": "1.1.0-p1",
        "sink": "jsonl",
        "source_versions": {"fixture-companyfacts": "2026-10"},
        "manifest_sha256": {"fixture-companyfacts": ["b" * 64]},
        "table_sha256": {"bronze.companyfacts": "c" * 64, "silver.financial_fact": "d" * 64},
    }


def _lines() -> list[str]:
    events = lineage.run_events(_receipt(), start_time="t0", end_time="t1")
    return lineage.dumps_lines(events).splitlines()


class _Server:
    """Records every POST body. `fail_on` is the 1-based request that gets a 500."""

    def __init__(self, fail_on: int | None = None) -> None:
        self.bodies: list[tuple[str, bytes]] = []
        self.fail_on = fail_on
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - stdlib naming
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                outer.bodies.append((self.path, body))
                status = 500 if len(outer.bodies) == outer.fail_on else 201
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args: object) -> None:  # keep test output quiet
                return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> _Server:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class MarquezPushTests(unittest.TestCase):
    def test_every_event_is_posted_byte_for_byte_to_the_lineage_endpoint(self) -> None:
        lines = _lines()
        with _Server() as server:
            sent = marquez.push_lines(lines, server.url + "/")
        self.assertEqual(sent, len(lines))
        self.assertEqual(len(server.bodies), len(lines))
        for (path, body), line in zip(server.bodies, lines, strict=True):
            self.assertEqual(path, "/api/v1/lineage")
            self.assertEqual(body, line.encode("utf-8"))
            self.assertIn(json.loads(body)["eventType"], {"START", "COMPLETE"})

    def test_push_stops_at_first_refused_event_and_names_it(self) -> None:
        lines = _lines()
        with _Server(fail_on=2) as server, self.assertRaises(marquez.PushError) as ctx:
            marquez.push_lines(lines, server.url)
        self.assertIn("line 2", str(ctx.exception))
        self.assertIn("HTTP 500", str(ctx.exception))
        self.assertEqual(len(server.bodies), 2)

    def test_unreachable_server_is_a_clear_error(self) -> None:
        with self.assertRaises(marquez.PushError) as ctx:
            marquez.push_lines(_lines(), "http://127.0.0.1:1", timeout=2)
        self.assertIn("could not reach", str(ctx.exception))

    def test_only_http_urls_are_accepted(self) -> None:
        for bad in ("file:///etc/passwd", "ftp://example.test", "localhost:5000"):
            with self.assertRaises(ValueError, msg=bad):
                marquez.endpoint_for(bad)
        self.assertEqual(
            marquez.endpoint_for("https://marquez.example.test/"),
            "https://marquez.example.test/api/v1/lineage",
        )


if __name__ == "__main__":
    unittest.main()
