"""Read-only JSON API over the warehouse (P2).

Every answer is "as we knew it on `as_of`": the bitemporal rule from
warehouse.as_of, applied per request. `as_of` defaults to today's date, read at
the HTTP edge; nothing below the edge reads the clock.

Responses are canonical JSON (sorted keys, Decimal values as exact text), so two
servers over the same warehouse return identical bytes for the same request.

Endpoints:

    GET /healthz                              liveness, ontology version, sink
    GET /ontology                             object and link types
    GET /issuers?limit=&offset=               issuers
    GET /issuers/{issuer_key}?as_of=          profile: issuer, filings, facts
    GET /facts?issuer=&concept=&as_of=&limit= financial facts as of a date
    GET /series/{series_id}/observations?as_of=&limit=&offset=

Stdlib only: http.server. This is the reference server; a Flight SQL or
DataFusion front end is the P2 follow-on, not a replacement for these answers.
"""

from __future__ import annotations

import sys
import traceback
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import canonical, reader, warehouse
from .ontology import Ontology

MAX_LIMIT = 1000
DEFAULT_LIMIT = 100


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _as_of(query: dict[str, str]) -> str:
    raw = query.get("as_of")
    if raw is None:
        return date.today().isoformat()  # read at the edge, once per request
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        raise ApiError(400, "as_of must be YYYY-MM-DD") from None


def _int(query: dict[str, str], name: str, default: int, *, minimum: int = 0) -> int:
    raw = query.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ApiError(400, f"{name} must be an integer") from None
    if value < minimum:
        raise ApiError(400, f"{name} must be at least {minimum}")
    return value


def _limit(query: dict[str, str], default: int = DEFAULT_LIMIT) -> int:
    value = _int(query, "limit", default, minimum=1)
    return min(value, MAX_LIMIT)


def _page(rows: list[dict], query: dict[str, str]) -> dict:
    offset = _int(query, "offset", 0)
    limit = _limit(query)
    return {
        "total": len(rows),
        "offset": offset,
        "limit": limit,
        "items": rows[offset : offset + limit],
    }


class Api:
    def __init__(self, data_root: Path, onto: Ontology) -> None:
        self.data_root = data_root
        self.onto = onto

    def route(self, path: str) -> tuple[int, dict]:
        url = urlparse(path)
        parts = [unquote(p) for p in url.path.split("/") if p]
        query = {k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items()}

        if parts == ["healthz"]:
            return 200, {
                "status": "ok",
                "ontology_version": self.onto.version,
                "sink": reader.latest_sink(self.data_root),
            }
        if parts == ["ontology"]:
            return 200, {
                "version": self.onto.version,
                "objects": sorted(self.onto.objects),
                "links": {
                    name: {"source": link.source, "target": link.target,
                           "cardinality": link.cardinality}
                    for name, link in sorted(self.onto.links.items())
                },
            }
        if parts == ["issuers"]:
            issuers = sorted(reader.load(self.data_root, "objects", "issuer"),
                             key=lambda r: r["issuer_key"])
            return 200, _page(issuers, query)
        if len(parts) == 2 and parts[0] == "issuers":
            return 200, self._profile(parts[1], query)
        if parts == ["facts"]:
            return 200, self._facts(query)
        if len(parts) == 3 and parts[0] == "series" and parts[2] == "observations":
            return 200, self._observations(parts[1], query)
        raise ApiError(404, "no such route")

    def _profile(self, issuer_key: str, query: dict[str, str]) -> dict:
        issuers = reader.index(self.data_root, "objects", "issuer", "issuer_key").get(
            issuer_key, []
        )
        if not issuers:
            raise ApiError(404, f"no issuer {issuer_key}")
        as_of = _as_of(query)
        filings = [
            f for f in reader.index(self.data_root, "objects", "filing", "issuer_key").get(
                issuer_key, []
            )
            if f["filed_date"] <= as_of
        ]
        facts = warehouse.as_of(
            reader.index(self.data_root, "silver", "financial_fact", "issuer_key").get(
                issuer_key, []
            ),
            knowledge_date=as_of,
        )
        return {
            "as_of": as_of,
            "issuer": issuers[0],
            "filings": sorted(filings, key=lambda r: (r["filed_date"], r["accession_number"])),
            "facts": _page(facts, query),
        }

    def _facts(self, query: dict[str, str]) -> dict:
        as_of = _as_of(query)
        if "issuer" in query:
            rows = reader.index(self.data_root, "silver", "financial_fact", "issuer_key").get(
                query["issuer"], []
            )
            if "concept" in query:
                rows = [r for r in rows if r["concept"] == query["concept"]]
        elif "concept" in query:
            rows = reader.index(self.data_root, "silver", "financial_fact", "concept").get(
                query["concept"], []
            )
        else:
            rows = reader.load(self.data_root, "silver", "financial_fact")
        facts = warehouse.as_of(rows, knowledge_date=as_of)
        return {"as_of": as_of, **_page(facts, query)}

    def _observations(self, series_id: str, query: dict[str, str]) -> dict:
        as_of = _as_of(query)
        rows = reader.index(
            self.data_root, "objects", "series_observation", "series_id"
        ).get(series_id, [])
        if not rows:
            raise ApiError(404, f"no series {series_id}")
        observations = warehouse.as_of_series(rows, knowledge_date=as_of)
        return {"as_of": as_of, "series_id": series_id, **_page(observations, query)}


def make_handler(api: Api) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "openib"

        def do_GET(self) -> None:  # noqa: N802 - http.server's name
            try:
                status, body = api.route(self.path)
            except ApiError as exc:
                status, body = exc.status, {"error": exc.message}
            except Exception:  # never leak internals to a client
                traceback.print_exc(file=sys.stderr)
                status, body = 500, {"error": "internal error"}
            payload = canonical.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return  # request logging is the reverse proxy's job

    return Handler


def make_server(data_root: Path, onto: Ontology, host: str, port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(Api(data_root, onto)))
