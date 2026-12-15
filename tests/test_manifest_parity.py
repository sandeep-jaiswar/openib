"""The committed Rust parity vectors must match the Python reference exactly.

If this fails, either the canonical rules changed on purpose (regenerate with
`python3 crates/ob-manifest/testdata/generate.py` and update the Rust crate),
or one side drifted. Both are reasons to stop and look, not to edit the file
by hand.
"""

from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
GENERATOR = REPO_ROOT / "crates/ob-manifest/testdata/generate.py"
COMMITTED = REPO_ROOT / "crates/ob-manifest/testdata/parity.json"


class ManifestParityTests(unittest.TestCase):
    def test_committed_vectors_match_python_reference(self) -> None:
        spec = importlib.util.spec_from_file_location("parity_generate", GENERATOR)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        committed = json.loads(COMMITTED.read_text(encoding="utf-8"))
        self.assertEqual(committed, module.build())

    def test_vectors_are_pure_ascii_on_disk(self) -> None:
        COMMITTED.read_bytes().decode("ascii")


if __name__ == "__main__":
    unittest.main()
