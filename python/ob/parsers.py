"""Pure parsers: one landed document in, bronze rows out.

Every parser takes the raw bytes of one document from the landing zone and
returns rows grouped by bronze table name. None of them may open a socket,
read the clock, read the environment or import urllib: determinism rules D1
and D4 depend on it, and tests/test_parsers.py checks it statically.

Money and quantities are parsed as Decimal, never float (D4). Each row carries
the sha256 of the document it came from (D6).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from decimal import Decimal, InvalidOperation


class TransformError(RuntimeError):
    pass


Rows = dict[str, list[dict]]
Parser = Callable[..., Rows]


def issuer_key(*, lei: str | None, cik: str | None) -> str:
    """Rule-based identity resolution.

    Deliberately boring: prefer the LEI, fall back to the CIK, and refuse to
    guess. A fuzzy name match would resolve more issuers and make the pipeline
    irreproducible, so ambiguous cases belong in a review queue instead
    (docs/adr/0004-rule-based-identity-resolution.md).
    """
    if lei:
        return f"lei:{lei.strip().upper()}"
    if cik:
        return f"cik:{str(cik).strip().lstrip('0').zfill(10)}"
    raise TransformError("cannot key an issuer with neither LEI nor CIK")


def decimal_value(value) -> Decimal:
    if isinstance(value, bool):
        raise TransformError(f"boolean is not a measure: {value!r}")
    try:
        # str() first: Decimal(float) would bake in binary rounding error.
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise TransformError(f"not a decimal value: {value!r}") from exc


def _exact_json(payload: bytes):
    """Parse JSON with numbers kept as Decimal, so no float ever exists (D4)."""
    return json.loads(payload, parse_float=Decimal)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _observation(
    *,
    series_id: str,
    day: str,
    value,
    unit: str | None,
    periodicity: str | None,
    knowledge_time: str,
    provenance_sha256: str,
) -> dict:
    return {
        "series_id": series_id,
        "value": decimal_value(value),
        "unit": unit,
        "periodicity": periodicity,
        "valid_from": day,
        "valid_to": day,
        "knowledge_time": knowledge_time,
        "provenance_sha256": provenance_sha256,
    }


def _series(series_id: str, title: str, unit: str | None, periodicity: str | None) -> dict:
    return {"series_id": series_id, "title": title, "unit": unit, "periodicity": periodicity}


# ---------------------------------------------------------------- SEC ----


def parse_companyfacts(payload: bytes, *, provenance_sha256: str, **_) -> Rows:
    """Flatten one SEC `companyfacts` document into bronze fact occurrences.

    This is the real SEC shape, so the same code path serves the vendored
    fixture and the live endpoint.
    """
    document = json.loads(payload)
    cik = document.get("cik")
    entity_name = document.get("entityName")
    if cik is None or not entity_name:
        raise TransformError("companyfacts document has no cik/entityName")

    key = issuer_key(lei=document.get("lei"), cik=cik)
    rows: list[dict] = []
    for taxonomy, concepts in sorted(document.get("facts", {}).items()):
        for concept, spec in sorted(concepts.items()):
            for unit, observations in sorted(spec.get("units", {}).items()):
                for obs in observations:
                    accession = obs.get("accn")
                    filed = obs.get("filed")
                    end = obs.get("end")
                    if not (accession and filed and end):
                        # Without an accession and a filed date we cannot say
                        # when this became knowable, so it cannot be loaded
                        # bitemporally. Dropping it is the honest option.
                        continue
                    rows.append(
                        {
                            "issuer_key": key,
                            "entity_name": entity_name,
                            "cik": str(cik),
                            "taxonomy": taxonomy,
                            "concept": concept,
                            "unit": unit,
                            "value": decimal_value(obs["val"]),
                            "valid_from": obs.get("start") or end,
                            "valid_to": end,
                            "knowledge_time": filed,
                            "accession_number": accession,
                            "form": obs.get("form"),
                            "fiscal_year": obs.get("fy"),
                            "fiscal_period": obs.get("fp"),
                            "periodicity": "duration" if obs.get("start") else "instant",
                            "provenance_sha256": provenance_sha256,
                        }
                    )
    return {"facts": rows}


# -------------------------------------------------------------- GLEIF ----


def parse_gleif_lei_records(payload: bytes, *, provenance_sha256: str, **_) -> Rows:
    """GLEIF LEI level 1 (JSON:API `lei-records`): the issuer identity anchor.

    Level 1 carries no CIK, so these issuers are keyed by LEI and are not
    merged with SEC issuers. Joining them needs a rule-based cross-reference,
    which is a P2 item.
    """
    issuers: list[dict] = []
    for record in _exact_json(payload).get("data", []):
        attrs = record.get("attributes") or {}
        lei = attrs.get("lei")
        entity = attrs.get("entity") or {}
        name = (entity.get("legalName") or {}).get("name")
        if not lei or not name:
            continue
        issuers.append(
            {
                "issuer_key": issuer_key(lei=lei, cik=None),
                "name": name,
                "cik": None,
                "lei": lei.strip().upper(),
                "jurisdiction": entity.get("jurisdiction"),
            }
        )
    return {"issuers": issuers}


# ----------------------------------------------------------- Treasury ----


def parse_treasury_avg_rates(payload: bytes, *, provenance_sha256: str, **_) -> Rows:
    """U.S. Treasury FiscalData: average interest rates on marketable debt.

    The response carries no publication timestamp, so knowledge_time is the
    record date. That overstates what was knowable on that day by up to a
    reporting lag; it is a documented approximation, not a fact about the
    publisher.
    """
    observations: list[dict] = []
    series: dict[str, dict] = {}
    for record in _exact_json(payload).get("data", []):
        amount = record.get("avg_interest_rate_amt")
        day = record.get("record_date")
        if amount in (None, "", "null") or not day:
            continue
        label = f"{record.get('security_type_desc', '')} {record.get('security_desc', '')}".strip()
        series_id = f"treasury-avg-rate:{_slug(label)}"
        series[series_id] = _series(series_id, label, "percent", "monthly")
        observations.append(
            _observation(
                series_id=series_id,
                day=day,
                value=amount,
                unit="percent",
                periodicity="monthly",
                knowledge_time=day,
                provenance_sha256=provenance_sha256,
            )
        )
    return {"observations": observations, "series": list(series.values())}


# ---------------------------------------------------------------- ECB ----


def parse_ecb_sdmx_json(payload: bytes, *, provenance_sha256: str, **_) -> Rows:
    """ECB Data Portal, SDMX-JSON. Series keys are colon-joined indices into
    the structure's series dimensions; observations are keyed by time index.

    knowledge_time is the document's own `prepared` timestamp (its date part),
    which is a property of the bytes and not of the clock.
    """
    document = _exact_json(payload)
    prepared = document["header"]["prepared"][:10]
    dimensions = document["structure"]["dimensions"]
    series_dims = dimensions["series"]
    time_values = dimensions["observation"][0]["values"]

    observations: list[dict] = []
    series: dict[str, dict] = {}
    for key, body in document["dataSets"][0].get("series", {}).items():
        chosen = {
            dim["id"]: dim["values"][int(index)]["id"]
            for dim, index in zip(series_dims, key.split(":"), strict=True)
        }
        currency = chosen.get("CURRENCY")
        denom = chosen.get("CURRENCY_DENOM")
        unit = f"{currency} per {denom}" if currency and denom else None
        series_id = "ecb-sdmx:EXR:" + ".".join(chosen[d["id"]] for d in series_dims)
        series[series_id] = _series(series_id, f"ECB exchange rate, {unit}", unit, "daily")
        for index, values in body.get("observations", {}).items():
            if not values or values[0] is None:
                continue
            observations.append(
                _observation(
                    series_id=series_id,
                    day=time_values[int(index)]["id"],
                    value=values[0],
                    unit=unit,
                    periodicity="daily",
                    knowledge_time=prepared,
                    provenance_sha256=provenance_sha256,
                )
            )
    return {"observations": observations, "series": list(series.values())}


# ---------------------------------------------------------------- FRED ----


def parse_fred_observations(
    payload: bytes, *, provenance_sha256: str, series_id: str | None = None, **_
) -> Rows:
    """FRED series observations. The series id is declared on the endpoint in
    the registry, because the response does not repeat it.

    Each observation's realtime_start is the vintage it was first published in,
    which is the knowledge_time. FRED marks missing values with ".", skipped here.
    """
    if not series_id:
        raise TransformError("FRED document: endpoint declares no series_id")
    document = _exact_json(payload)
    unit = document.get("units") or None
    observations: list[dict] = []
    for record in document.get("observations", []):
        value = record.get("value")
        if value in (None, "", "."):
            continue
        observations.append(
            _observation(
                series_id=f"fred:{series_id}",
                day=record["date"],
                value=value,
                unit=unit,
                periodicity="daily",
                knowledge_time=record["realtime_start"],
                provenance_sha256=provenance_sha256,
            )
        )
    series_rows = (
        [_series(f"fred:{series_id}", f"FRED {series_id}", unit, None)] if observations else []
    )
    return {"observations": observations, "series": series_rows}


# ------------------------------------------------------------ registry ----

PARSERS: dict[str, Parser] = {
    "sec-edgar-companyfacts": parse_companyfacts,
    "fixture-companyfacts": parse_companyfacts,
    "gleif-lei-level1": parse_gleif_lei_records,
    "fixture-gleif-lei-level1": parse_gleif_lei_records,
    "treasury-fiscaldata": parse_treasury_avg_rates,
    "fixture-treasury-fiscaldata": parse_treasury_avg_rates,
    "ecb-data-portal": parse_ecb_sdmx_json,
    "fixture-ecb-data-portal": parse_ecb_sdmx_json,
    "fred": parse_fred_observations,
    "fixture-fred": parse_fred_observations,
}
