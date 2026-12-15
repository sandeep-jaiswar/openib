"""Push OpenLineage run events to Marquez or any OpenLineage consumer (P2).

This is an edge module. It does network I/O, which the transforms never do
(determinism rule D1 and the import tests). `ob run` writes the events to
data/lineage/<date>.jsonl. This module reads that file and POSTs each event,
one per request, to `<url>/api/v1/lineage`.

Marquez upserts by runId and eventType, so pushing the same file twice is safe.
The push stops at the first event the server refuses and reports its line
number, so a retry starts from a known place.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from typing import Any

ENDPOINT_PATH = "/api/v1/lineage"
USER_AGENT = "openib-lineage/1"


class PushError(RuntimeError):
    """The server refused an event, or could not be reached."""


def endpoint_for(url: str) -> str:
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"lineage URL must be http or https: {url!r}")
    return url.rstrip("/") + ENDPOINT_PATH


def push_lines(
    lines: Iterable[str],
    url: str,
    *,
    opener: Callable[..., Any] = urllib.request.urlopen,
    timeout: float = 10.0,
) -> int:
    """POST each non-empty JSON line. Returns the number of events accepted."""
    endpoint = endpoint_for(url)
    sent = 0
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        request = urllib.request.Request(
            endpoint,
            data=line.encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        )
        try:
            with opener(request, timeout=timeout) as response:
                status = response.status
        except urllib.error.HTTPError as exc:
            raise PushError(f"line {number}: HTTP {exc.code} from {endpoint}") from None
        except (urllib.error.URLError, OSError) as exc:
            raise PushError(f"line {number}: could not reach {endpoint} ({exc})") from None
        if not 200 <= status < 300:
            raise PushError(f"line {number}: HTTP {status} from {endpoint}")
        sent += 1
    return sent
