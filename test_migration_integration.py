"""Regression checks for versioned retrieval, memory gates, context and MCP."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from migration_context import PROMPT_LIMIT, assemble
from migration_knowledge import VERSIONS, Knowledge
from migration_mcp import connect


class MigrationIntegrationTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.knowledge = Knowledge(Path(folder) / "knowledge.sqlite3")
        self.knowledge.initialize()

    def test_versioned_index_refresh_keeps_memories(self):
        query = "OptionError mode.use_inf_as_na seaborn"
        docs = self.knowledge.search(query, **VERSIONS)
        self.assertEqual(docs[0]["id"], "pd3-inf-option")
        self.assertEqual(self.knowledge.search(query, **{**VERSIONS, "target_version": "2.3.3"}), [])
        report = {"passed": True, "case": "seaborn", "task": "Preserve plot handling of inf",
                  "acceptance": {"passed": False}, "modified": ["seaborn/_core/plot.py"],
                  "knowledge": {"documents": docs}}
        self.assertIsNone(self.knowledge.remember(report, query))
        report["acceptance"]["passed"] = True
        key = self.knowledge.remember(report, query)
        self.knowledge.initialize()
        recalled = self.knowledge.recall(query, "seaborn", **VERSIONS)
        self.assertEqual([item["memory_id"] for item in recalled], [key])
        self.assertEqual(self.knowledge.recall("format parquet", "seaborn", **VERSIONS), [])

    def test_actual_mcp_lookup_and_recall(self):
        query = "StringDtype na_value numpy StringDType xarray"
        args = {"query": query, **VERSIONS}
        with connect(self.knowledge.path) as lookup:
            docs = lookup("search_migration_docs", args)
            self.assertEqual({row["id"] for row in docs} & {"pd3-strings", "np22-strings"},
                             {"pd3-strings", "np22-strings"})
            self.assertEqual(lookup("recall_verified_migrations", {**args, "package": "xarray"}), [])
            identifier = self.knowledge.remember(
                {"passed": True, "case": "xarray", "task": "Preserve string dtype",
                 "acceptance": {"passed": True}, "modified": ["xarray/example.py"],
                 "knowledge": {"documents": docs}}, query,
            )
            self.assertEqual(lookup("recall_verified_migrations", {**args, "package": "xarray"})[0]["memory_id"],
                             identifier)

    def test_mcp_exposes_hybrid_metadata_and_strict_vector_failure(self):
        with connect(self.knowledge.path) as lookup:
            result = lookup("search_migration_docs", {"query": "mode.use_inf_as_na", **VERSIONS,
                                                     "mode": "hybrid"}, details=True)
            self.assertEqual(result["records"][0]["id"], "pd3-inf-option")
            self.assertTrue(result["metadata"]["degraded"])
            self.assertEqual(result["metadata"]["mode"], "bm25")
            with self.assertRaises(RuntimeError):
                lookup("search_migration_docs", {"query": "infinity", **VERSIONS, "mode": "vector"})

    def test_context_retains_original_and_current_failure(self):
        original = {"task": "Preserve StringDtype", "test_source": "x" * 5000,
                    "migration_note": "Version-specific context", "deepest_trace_frames": [],
                    "baseline": {"old": {"ok": True, "log": ""}, "new": {"ok": False, "log": "ORIGINAL"}}}
        failure = {"old": {"ok": False, "log": "CURRENT"}, "new": {"ok": True, "log": ""}}
        steps = [{"action": {"action": "edit", "path": "example.py"}, "feedback": {"tests": failure}}]
        steps += [{"action": {"action": "read"}, "feedback": "z" * 50000}] * 3
        messages, metrics = assemble(
            "SYSTEM", original, steps, {"example.py"}, [], [], patch="+dtype = object",
        )
        snapshot = json.loads(messages[-1]["content"])
        self.assertLessEqual(metrics["characters"], PROMPT_LIMIT)
        self.assertEqual(snapshot["original_failure"], "ORIGINAL")
        self.assertEqual(snapshot["latest_dual_version_checks"]["old"]["log_tail"], "CURRENT")
        self.assertEqual(snapshot["candidate_patch_excerpt"], ["+dtype = object"])
        self.assertIn({"action": "edit", "path": "example.py", "visible": {"old": False, "new": True}},
                      snapshot["attempt_summaries"])


if __name__ == "__main__":
    unittest.main()
