"""Writes parity.json: the vectors that every Rust build must reproduce.

The Python reference (python/ob/canonical.py) is the source of truth. Run
`python3 crates/ob-manifest/testdata/generate.py` after changing the canonical
rules on purpose; tests/test_manifest_parity.py fails if the committed file is
stale. The Rust side (tests/parity.rs) reads the same file.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "python"))

from ob import canonical  # noqa: E402

FIXTURE_FILES = [
    "tests/fixtures/gleif/lei-records.json",
    "tests/fixtures/ecb/eur-usd-daily.json",
    "tests/fixtures/sec-companyfacts/CIK0000320193.json",
]

CASES: dict[str, object] = {
    "empty_object": {},
    "empty_array": [],
    "nested_sorted_keys": {"z": 1, "a": [None, True, False], "m": {"b": 2, "a": 1}},
    "ascii_escapes": 'quote " backslash \\ newline \n tab \t cr \r',
    "control_and_del": "\u0001\u001f\u007f",
    "non_ascii_bmp": "café — naïve",
    "non_bmp_emoji": "launch 🚀 ok",
    "unicode_key_order": {"é": 1, "z": 2, "a": 3, "😀": 4},
    "decimal_as_string": {"value": "1234.500000000000000000", "unit": "USD"},
    "big_int": 9007199254740993,
    "negative_int": -42,
    "slash_not_escaped": "https://api.example.test/v1/facts",
}


def build() -> dict:
    vectors = []
    for name, value in CASES.items():
        text = canonical.dumps(value)
        vectors.append(
            {
                "name": name,
                "input": value,
                "dumps": text,
                "sha256": canonical.sha256_bytes(text.encode("utf-8")),
            }
        )
    files = [
        {"path": rel, "sha256": canonical.sha256_file(ROOT / rel)}
        for rel in FIXTURE_FILES
    ]
    return {"vectors": vectors, "files": files}


def main() -> None:
    out = ROOT / "crates/ob-manifest/testdata/parity.json"
    text = json.dumps(build(), indent=2, sort_keys=True, ensure_ascii=True) + "\n"
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
