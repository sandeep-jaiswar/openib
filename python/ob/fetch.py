"""The landing zone: the only part of the system allowed to touch the network.

Determinism rule D1. Fetch writes content-addressed bytes plus a manifest.
Every transform downstream reads the manifest and never the network, which is
what makes a rebuild of 2024 in 2027 produce 2024's answer.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from . import canonical
from .sources import Source

USER_AGENT = "openib/0.1 (+https://github.com/sandeep-jaiswar/openib)"


@dataclass(frozen=True)
class Blob:
    source_id: str
    source_version: str
    endpoint_key: str
    url: str
    sha256: str
    bytes: int
    # fetched_at is provenance, never an input to a transform. Nothing
    # downstream may read it, or the output would depend on wall clock (D4).
    fetched_at: str
    series_id: str | None = None


class FetchError(RuntimeError):
    pass


def landing_path(root: Path, sha256: str) -> Path:
    return root / "raw" / sha256[:2] / sha256


def manifest_path(root: Path, logical_date: str, source_id: str) -> Path:
    return root / "manifests" / logical_date / f"{source_id}.json"


class Throttle:
    """Minimum interval between requests for one source (P1 rate limit)."""

    def __init__(
        self,
        rate_per_sec: float | None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._interval = 1.0 / rate_per_sec if rate_per_sec else 0.0
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None

    def wait(self) -> None:
        if not self._interval:
            return
        now = self._clock()
        if self._last is not None and now - self._last < self._interval:
            self._sleep(self._interval - (now - self._last))
            now = self._clock()
        self._last = now


def completed_blobs(data_root: Path, logical_date: str, source: Source) -> list[Blob] | None:
    """Return the blobs of an earlier complete fetch of this date, if any.

    A manifest counts as complete only if it was written for the same source
    version, covers every endpoint in the registry, and every blob it names is
    still in the landing zone. Resuming then needs no network at all.
    """
    path = manifest_path(data_root, logical_date, source.id)
    if not path.exists():
        return None
    doc = json.loads(path.read_text(encoding="utf-8"))
    if doc.get("source_version") != source.source_version:
        return None
    raw = doc.get("blobs", [])
    if [b["endpoint_key"] for b in raw] != [e.key for e in source.endpoints]:
        return None
    # A manifest written before an endpoint gained a declared series_id is stale.
    if [b.get("series_id") for b in raw] != [e.series_id for e in source.endpoints]:
        return None
    if not all(landing_path(data_root, b["sha256"]).exists() for b in raw):
        return None
    return [Blob(**b) for b in raw]


def fetch_source(
    source: Source,
    *,
    data_root: Path,
    repo_root: Path,
    logical_date: str,
    fetched_at: str,
    offline: bool = False,
    refetch: bool = False,
    opener: Callable | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[Blob]:
    if not refetch:
        resumed = completed_blobs(data_root, logical_date, source)
        if resumed is not None:
            return resumed

    blobs: list[Blob] = []
    throttle = Throttle(source.rate_limit_per_sec, sleep=sleep)
    for endpoint in source.endpoints:
        if source.transport == "file":
            payload = _read_file(repo_root, source, endpoint)
        elif source.transport == "https":
            if offline:
                raise FetchError(
                    f"{source.id}: --offline refuses network transport "
                    f"'{source.transport}'"
                )
            payload = _read_https(
                endpoint.url,
                max_retries=source.max_retries,
                throttle=throttle,
                opener=opener,
                sleep=sleep,
            )
        else:
            raise FetchError(f"{source.id}: unknown transport {source.transport!r}")

        sha = canonical.sha256_bytes(payload)
        target = landing_path(data_root, sha)
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            # Content-addressed, so an existing file with this name already has
            # these exact bytes. Re-fetching the same document is a no-op.
            target.write_bytes(payload)
        blobs.append(
            Blob(
                source_id=source.id,
                source_version=source.source_version,
                endpoint_key=endpoint.key,
                url=endpoint.url,
                sha256=sha,
                bytes=len(payload),
                fetched_at=fetched_at,
                series_id=endpoint.series_id,
            )
        )

    out = manifest_path(data_root, logical_date, source.id)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {
                "logical_date": logical_date,
                "source_id": source.id,
                "source_version": source.source_version,
                "blobs": [asdict(b) for b in blobs],
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return blobs


def _read_file(repo_root: Path, source: Source, endpoint) -> bytes:
    if not source.root:
        raise FetchError(f"{source.id}: transport 'file' requires a root")
    path = (repo_root / source.root / endpoint.url).resolve()
    fixture_root = (repo_root / source.root).resolve()
    if not path.is_relative_to(fixture_root):
        raise FetchError(f"{source.id}: endpoint {endpoint.key} escapes its root")
    if not path.exists():
        raise FetchError(f"{source.id}: missing fixture {path}")
    return path.read_bytes()


RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def _retry_delay(attempt: int, retry_after: str | None) -> float:
    """Honour Retry-After when the server gives seconds; else capped exponential."""
    if retry_after and retry_after.strip().isdigit():
        return float(min(int(retry_after), 120))
    return float(min(2**attempt, 60))


def _read_https(
    url: str,
    *,
    max_retries: int = 3,
    throttle: Throttle | None = None,
    opener: Callable | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> bytes:
    """One endpoint, politely: rate-limited, retried on transient failures only.

    Retries cover 429 and 5xx responses and connection-level errors. A 4xx
    other than 429 is a real answer and is raised at once, never retried.
    """
    open_url = opener or urllib.request.urlopen
    attempt = 0
    while True:
        if throttle is not None:
            throttle.wait()
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with open_url(request, timeout=60) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRYABLE_STATUS or attempt >= max_retries:
                raise FetchError(f"{url}: HTTP {exc.code}") from exc
            delay = _retry_delay(attempt, exc.headers.get("Retry-After"))
        except urllib.error.URLError as exc:
            if attempt >= max_retries:
                raise FetchError(f"{url}: {exc}") from exc
            delay = _retry_delay(attempt, None)
        attempt += 1
        sleep(delay)


def read_manifests(data_root: Path, logical_date: str) -> list[dict]:
    directory = data_root / "manifests" / logical_date
    if not directory.exists():
        return []
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(directory.glob("*.json"))]


def load_blob(data_root: Path, sha256: str) -> bytes:
    path = landing_path(data_root, sha256)
    if not path.exists():
        raise FetchError(f"blob {sha256} is not in the landing zone")
    actual = canonical.sha256_file(path)
    if actual != sha256:
        # The landing zone is immutable by construction; a mismatch means it was
        # edited underneath us and nothing downstream can be trusted.
        raise FetchError(f"blob {sha256} is corrupt (hashes to {actual})")
    return path.read_bytes()
