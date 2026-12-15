"""Ontology codegen (P2): the generated code is current, typed, and executable."""

from __future__ import annotations

import sys
import unittest
from dataclasses import fields
from decimal import Decimal
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "python"))

from ob import codegen, ontology  # noqa: E402

ONTO = ontology.load(REPO_ROOT / "ontology" / "v1.toml")


class TestGeneratedCodeIsCurrent(unittest.TestCase):
    def test_committed_files_match_a_fresh_render(self) -> None:
        """The drift check: a changed declaration without a regeneration fails here."""
        self.assertEqual(codegen.stale(REPO_ROOT, ONTO), [])

    def test_render_is_deterministic(self) -> None:
        self.assertEqual(codegen.render_python(ONTO), codegen.render_python(ONTO))
        self.assertEqual(codegen.render_ddl(ONTO), codegen.render_ddl(ONTO))


class TestTypedAccessors(unittest.TestCase):
    def test_every_object_type_has_a_dataclass(self) -> None:
        from ob import types_gen

        for name in ONTO.objects:
            self.assertTrue(hasattr(types_gen, name), name)

    def test_required_properties_have_no_default(self) -> None:
        from ob import types_gen

        issuer_fields = {f.name: f for f in fields(types_gen.Issuer)}
        self.assertIsNotNone(issuer_fields["issuer_key"])
        with self.assertRaises(TypeError):
            types_gen.Issuer(name="x")  # issuer_key is required

    def test_decimal_is_decimal_never_float(self) -> None:
        from ob import types_gen

        fact = types_gen.FinancialFact(
            issuer_key="cik:0000320193",
            taxonomy="us-gaap",
            concept="Revenues",
            value=Decimal("391035000000"),
            unit="USD",
            accession_number="0000320193-24-000081",
            provenance_sha256="0" * 64,
            valid_from="2023-10-01",
            valid_to="2024-09-28",
            knowledge_time="2024-11-01",
        )
        self.assertIsInstance(fact.value, Decimal)
        self.assertNotIn("float", (REPO_ROOT / "python" / "ob" / "types_gen.py").read_text())

    def test_generated_module_carries_the_declared_version(self) -> None:
        from ob import types_gen

        self.assertEqual(types_gen.ONTOLOGY_VERSION, ONTO.version)
        self.assertEqual(types_gen.PRIMARY_KEYS["Issuer"], ("issuer_key",))


class TestDDL(unittest.TestCase):
    def test_one_table_per_object_and_per_link(self) -> None:
        ddl = (REPO_ROOT / "warehouse" / "ddl" / "v1.sql").read_text()
        self.assertEqual(ddl.count("CREATE TABLE"), len(ONTO.objects) + len(ONTO.links))

    def test_ddl_executes_in_duckdb(self) -> None:
        try:
            import duckdb
        except ImportError:
            self.skipTest("duckdb not installed (lakehouse extra)")
        con = duckdb.connect()
        con.execute((REPO_ROOT / "warehouse" / "ddl" / "v1.sql").read_text())
        tables = {row[0] for row in con.execute("show tables").fetchall()}
        self.assertIn("financial_fact", tables)
        self.assertIn("link_filed_by", tables)
        value_type = con.execute(
            "select data_type from information_schema.columns "
            "where table_name='financial_fact' and column_name='value'"
        ).fetchone()[0]
        self.assertTrue(value_type.startswith("DECIMAL"))


if __name__ == "__main__":
    unittest.main()
