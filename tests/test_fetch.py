"""Fetch hardening (P1): throttling, retries and resume. Offline, no network.

The opener and the sleep function are injected, so retry timing and request
counts are asserted exactly rather than measured against a real server.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "python"))

from ob import canonical, fetch  # noqa: E402
from ob.sources import Endpoint, Source  # noqa: E402


class FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> bool:
        return False

    def read(self) -> bytes:
        return self._body


class ScriptedOpener:
    """Plays back a script: each item is bytes (success) or an exception to raise."""

    def __init__(self, script) -> None:
        self.script = list(script)
        self.calls = 0

    def __call__(self, request, timeout=None):
        self.calls += 1
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return FakeResponse(item)


def http_error(code: int, retry_after: str | None = None) -> urllib.error.HTTPError:
    headers = {"Retry-After": retry_after} if retry_after else {}
    return urllib.error.HTTPError("https://example.test/x", code, "err", headers, None)


def https_source(max_retries: int = 3, rate: float | None = None) -> Source:
    return Source(
        id="test-https",
        name="test",
        publisher="test",
        transport="https",
        version="1",
        profiles=("full",),
        endpoints=(Endpoint(key="one", url="https://example.test/one"),),
        rate_limit_per_sec=rate,
        max_retries=max_retries,
    )


class TestRetries(unittest.TestCase):
    def test_transient_503_is_retried_then_succeeds(self) -> None:
        sleeps: list[float] = []
        opener = ScriptedOpener([http_error(503), http_error(502), b"payload"])
        body = fetch._read_https(
            "https://example.test/x", opener=opener, sleep=sleeps.append
        )
        self.assertEqual(body, b"payload")
        self.assertEqual(opener.calls, 3)
        self.assertEqual(sleeps, [1.0, 2.0])

    def test_client_error_is_not_retried(self) -> None:
        opener = ScriptedOpener([http_error(404), b"never"])
        with self.assertRaises(fetch.FetchError):
            fetch._read_https("https://example.test/x", opener=opener, sleep=lambda _: None)
        self.assertEqual(opener.calls, 1)

    def test_retry_after_header_is_honoured(self) -> None:
        sleeps: list[float] = []
        opener = ScriptedOpener([http_error(429, retry_after="7"), b"ok"])
        fetch._read_https("https://example.test/x", opener=opener, sleep=sleeps.append)
        self.assertEqual(sleeps, [7.0])

    def test_gives_up_after_max_retries(self) -> None:
        opener = ScriptedOpener([http_error(503)] * 3)
        with self.assertRaises(fetch.FetchError):
            fetch._read_https(
                "https://example.test/x", max_retries=2, opener=opener, sleep=lambda _: None
            )
        self.assertEqual(opener.calls, 3)

    def test_connection_errors_are_retried(self) -> None:
        opener = ScriptedOpener([urllib.error.URLError("reset"), b"ok"])
        self.assertEqual(
            fetch._read_https("https://example.test/x", opener=opener, sleep=lambda _: None),
            b"ok",
        )


class TestThrottle(unittest.TestCase):
    def test_requests_are_spaced_by_the_declared_rate(self) -> None:
        now = [0.0]
        sleeps: list[float] = []

        def clock() -> float:
            return now[0]

        def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            now[0] += seconds

        throttle = fetch.Throttle(4.0, clock=clock, sleep=sleep)
        for _ in range(3):
            throttle.wait()
        self.assertEqual(sleeps, [0.25, 0.25])

    def test_no_rate_means_no_waiting(self) -> None:
        sleeps: list[float] = []
        throttle = fetch.Throttle(None, sleep=sleeps.append)
        for _ in range(5):
            throttle.wait()
        self.assertEqual(sleeps, [])


class TestResume(unittest.TestCase):
    def test_complete_manifest_is_reused_without_the_network(self) -> None:
        source = https_source()
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp)
            first = ScriptedOpener([b"document"])
            fetch.fetch_source(
                source,
                data_root=data_root,
                repo_root=REPO_ROOT,
                logical_date="2026-10-09",
                fetched_at="2026-10-09T00:00:00+00:00",
                opener=first,
                sleep=lambda _: None,
            )
            self.assertEqual(first.calls, 1)

            second = ScriptedOpener([])  # any network call would raise IndexError
            blobs = fetch.fetch_source(
                source,
                data_root=data_root,
                repo_root=REPO_ROOT,
                logical_date="2026-10-09",
                fetched_at="2026-12-16T00:00:00+00:00",
                opener=second,
                sleep=lambda _: None,
            )
            self.assertEqual(second.calls, 0)
            self.assertEqual(blobs[0].sha256, canonical.sha256_bytes(b"document"))

    def test_manifest_from_before_a_registry_change_is_refetched(self) -> None:
        source = Source(
            id="test-https",
            name="test",
            publisher="test",
            transport="https",
            version="1",
            profiles=("full",),
            endpoints=(Endpoint(key="one", url="https://example.test/one", series_id="DGS10"),),
        )
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp)
            canonical_blob = canonical.sha256_bytes(b"x")
            landing = fetch.landing_path(data_root, canonical_blob)
            landing.parent.mkdir(parents=True)
            landing.write_bytes(b"x")
            manifest = fetch.manifest_path(data_root, "2026-10-09", source.id)
            manifest.parent.mkdir(parents=True)
            manifest.write_text(
                json.dumps(
                    {
                        "source_version": source.source_version,
                        "blobs": [
                            {
                                "endpoint_key": "one",
                                "sha256": canonical_blob,
                                "url": "https://example.test/one",
                                "source_id": source.id,
                                "source_version": source.source_version,
                                "bytes": 1,
                                "fetched_at": "x",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            self.assertIsNone(fetch.completed_blobs(data_root, "2026-10-09", source))

    def test_incomplete_manifest_is_refetched(self) -> None:
        source = https_source()
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp)
            manifest = fetch.manifest_path(data_root, "2026-10-09", source.id)
            manifest.parent.mkdir(parents=True)
            manifest.write_text(
                json.dumps(
                    {
                        "source_version": source.source_version,
                        "blobs": [
                            {
                                "endpoint_key": "one",
                                "sha256": "0" * 64,
                                "source_id": source.id,
                                "source_version": source.source_version,
                                "url": "https://example.test/one",
                                "bytes": 1,
                                "fetched_at": "x",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            self.assertIsNone(fetch.completed_blobs(data_root, "2026-10-09", source))


if __name__ == "__main__":
    unittest.main()
